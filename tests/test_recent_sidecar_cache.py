"""TDD and contract tests for Task 1.3: Redline list_recent_sidecars() memoization
and ETag / 304 Not Modified on GET /recent.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import importlib.util
import json
import os
import sys
import threading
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


_WIN_KERNEL32 = None


def _get_win_kernel32():
    global _WIN_KERNEL32
    if _WIN_KERNEL32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.argtypes = []
        k32.GetCurrentProcess.restype = ctypes.wintypes.HANDLE
        k32.GetProcessIoCounters.argtypes = [ctypes.wintypes.HANDLE, ctypes.POINTER(_IO_COUNTERS)]
        k32.GetProcessIoCounters.restype = ctypes.wintypes.BOOL
        _WIN_KERNEL32 = k32
    return _WIN_KERNEL32


def _read_io_counters() -> tuple[int, int]:
    if os.name != "nt":
        return (0, 0)
    k32 = _get_win_kernel32()
    counters = _IO_COUNTERS()
    handle = k32.GetCurrentProcess()
    if not k32.GetProcessIoCounters(handle, ctypes.byref(counters)):
        raise OSError(ctypes.get_last_error(), "GetProcessIoCounters failed")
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


def test_recent_response_cache_skips_per_row_resolve_and_hashing_on_warm_200_and_304(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]
    common = redline_env["common"]

    r1 = client.get("/recent")
    assert r1.status_code == 200
    assert len(r1.json()["items"]) == 4
    etag1 = r1.headers["etag"]

    resolve_calls: list[str] = []
    list_calls: list[int] = []
    dumps_calls: list[int] = []
    sha_calls: list[int] = []

    orig_resolve = api_mod._resolve
    orig_list = common.list_recent_sidecars
    orig_dumps = api_mod.json.dumps
    orig_sha256 = api_mod.hashlib.sha256

    monkeypatch.setattr(api_mod, "_resolve", lambda p: resolve_calls.append(p) or orig_resolve(p))
    monkeypatch.setattr(common, "list_recent_sidecars", lambda *a, **kw: list_calls.append(1) or orig_list(*a, **kw))
    monkeypatch.setattr(api_mod.json, "dumps", lambda *a, **kw: dumps_calls.append(1) or orig_dumps(*a, **kw))
    monkeypatch.setattr(api_mod.hashlib, "sha256", lambda *a, **kw: sha_calls.append(1) or orig_sha256(*a, **kw))

    r_warm_200 = client.get("/recent")
    assert r_warm_200.status_code == 200
    assert r_warm_200.content == r1.content
    assert r_warm_200.headers["etag"] == etag1

    r_warm_304 = client.get("/recent", headers={"If-None-Match": etag1})
    assert r_warm_304.status_code == 304
    assert r_warm_304.content == b""
    assert r_warm_304.headers["etag"] == etag1

    assert resolve_calls == []
    assert list_calls == []
    assert dumps_calls == []
    assert sha_calls == []


def test_recent_response_cache_invalidates_on_save_annotations(redline_env):
    client: TestClient = redline_env["client"]
    doc0, _sc0 = redline_env["docs"][0]

    r1 = client.get("/recent")
    assert r1.status_code == 200
    etag1 = r1.headers["etag"]
    by_name_1 = {Path(item["path"]).name: item for item in r1.json()["items"]}
    assert by_name_1["doc_0.md"]["openCount"] == 1
    assert by_name_1["doc_0.md"]["sentCount"] == 0

    r_save = client.post(
        "/annotations",
        json={
            "path": str(doc0),
            "items": [{"id": "n0", "status": "sent"}, {"id": "n0b", "status": "sent"}],
            "sessionId": "sess-1",
        },
    )
    assert r_save.status_code == 200

    # Immediate poll with old ETag must NOT return 304 and must reflect updated counts
    r2 = client.get("/recent", headers={"If-None-Match": etag1})
    assert r2.status_code == 200
    assert r2.headers["etag"] != etag1
    by_name_2 = {Path(item["path"]).name: item for item in r2.json()["items"]}
    assert by_name_2["doc_0.md"]["openCount"] == 0
    assert by_name_2["doc_0.md"]["sentCount"] == 2


def test_recent_response_cache_reflects_grants_and_env_changes_immediately(
    redline_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]
    common = redline_env["common"]
    home: Path = redline_env["home"]
    workspace: Path = redline_env["workspace"]
    wp = api_mod.wp
    wp.clear_agent_paths()

    try:
        outside_dir = tmp_path / "outside_ws"
        outside_doc = _write_md(outside_dir / "granted_doc.md", "# Granted\n")
        sens_doc = _write_md(workspace / ".env.json", '{"k": 1}\n')
        home_doc = _write_md(home / "home_note.md", "# Home Note\n")

        for idx, doc in enumerate((outside_doc, sens_doc, home_doc), start=10):
            sc = common.central_sidecar_path(doc.resolve(), home)
            common.write_sidecar_atomic(
                sc,
                [{"id": f"x{idx}", "status": "open"}],
                target_file=doc.resolve(),
                storage="central",
            )
            os.utime(sc, ns=(1_750_000_000_000_000_000 + idx * 1_000_000_000,) * 2)

        names = lambda: {Path(i["path"]).name for i in client.get("/recent").json()["items"]}  # noqa: E731

        # Initial warm cache: outside_doc, .env.json, and home_note.md are all blocked
        assert "granted_doc.md" not in names()
        assert ".env.json" not in names()
        assert "home_note.md" not in names()

        # 1. register_agent_path immediately exposes granted_doc.md
        wp.register_agent_path(str(outside_doc), "sess-grant")
        assert "granted_doc.md" in names()

        # 2. release_session immediately hides granted_doc.md
        wp.release_session("sess-grant")
        assert "granted_doc.md" not in names()

        # 3. clear_agent_paths immediately hides granted_doc.md
        wp.register_agent_path(str(outside_doc), "sess-grant-2")
        assert "granted_doc.md" in names()
        wp.clear_agent_paths()
        assert "granted_doc.md" not in names()

        # 4. REDLINE_ALLOW_SENSITIVE_PATHS env change immediately exposes .env.json
        monkeypatch.setenv("REDLINE_ALLOW_SENSITIVE_PATHS", "1")
        assert ".env.json" in names()
        monkeypatch.setenv("REDLINE_ALLOW_SENSITIVE_PATHS", "")
        assert ".env.json" not in names()

        # 5. REDLINE_WORKSPACE_ROOTS + REDLINE_ALLOW_HERMES_HOME env changes reflect immediately
        monkeypatch.setenv("REDLINE_WORKSPACE_ROOTS", os.pathsep.join([str(outside_dir), str(home)]))
        assert names() == {"granted_doc.md"}
        monkeypatch.setenv("REDLINE_ALLOW_HERMES_HOME", "1")
        assert names() == {"granted_doc.md", "home_note.md"}
    finally:
        wp.clear_agent_paths()


def test_recent_response_cache_ttl_expiry_drops_deleted_file_and_stays_bounded(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]
    doc3, _sc3 = redline_env["docs"][3]

    clock = [1000.0]
    monkeypatch.setattr(api_mod, "_monotonic", lambda: clock[0])

    r1 = client.get("/recent")
    assert r1.status_code == 200
    assert len(r1.json()["items"]) == 4

    # Delete target file without touching annotations dir
    doc3.unlink()

    # Within TTL, cached response is served; once TTL expires, deleted file is dropped
    clock[0] += api_mod._RECENT_FRESH_TTL_S + 0.05
    r_after_ttl = client.get("/recent")
    assert r_after_ttl.status_code == 200
    assert [Path(i["path"]).name for i in r_after_ttl.json()["items"]] == [
        "doc_2.md",
        "doc_1.md",
        "doc_0.md",
    ]
    assert r_after_ttl.headers["etag"] != r1.headers["etag"]

    # Bounded size invariant across many distinct session_id keys
    for idx in range(api_mod._RECENT_CACHE_MAX_ENTRIES + 20):
        client.get("/recent", params={"session_id": f"ephemeral-{idx}"})
    assert len(api_mod._RECENT_RESPONSE_CACHE) <= api_mod._RECENT_CACHE_MAX_ENTRIES


def test_recent_response_cache_thread_safe_concurrent_reads_and_invalidation(redline_env):
    client: TestClient = redline_env["client"]
    doc0, _sc0 = redline_env["docs"][0]
    barrier = threading.Barrier(6)
    errors: list[BaseException] = []

    def _reader(worker_id: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            last_etag: str | None = None
            for step in range(15):
                headers = {"If-None-Match": last_etag} if (last_etag and step % 2 == 1) else {}
                resp = client.get("/recent", headers=headers)
                assert resp.status_code in (200, 304)
                last_etag = resp.headers.get("etag")
                assert last_etag
                if resp.status_code == 200:
                    data = resp.json()
                    assert isinstance(data.get("items"), list)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _writer() -> None:
        try:
            barrier.wait(timeout=5.0)
            for step in range(5):
                items = [{"id": f"c{i}", "status": "open"} for i in range(step + 1)]
                resp = client.post(
                    "/annotations",
                    json={"path": str(doc0), "items": items, "sessionId": "sess-1"},
                )
                assert resp.status_code == 200
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_reader, args=(i,)) for i in range(5)]
    threads.append(threading.Thread(target=_writer))
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == [], f"Concurrent /recent errors: {errors}"
    final_items = {Path(i["path"]).name: i for i in client.get("/recent").json()["items"]}
    assert final_items["doc_0.md"]["openCount"] == 5


def test_load_common_registers_sys_modules_before_exec_module(monkeypatch: pytest.MonkeyPatch):
    api_mod = _load("redline_plugin_api_sysmod_test", ROOT / "dashboard" / "plugin_api.py")

    # Even if sys.modules["redline_common"] was set to None, _load_common must register module BEFORE exec_module
    saved = sys.modules.get("redline_common")
    seen_during_exec: list[object] = []
    orig_spec_from_file = importlib.util.spec_from_file_location

    def spy_spec_from_file(name: str, location, *args, **kwargs):
        spec = orig_spec_from_file(name, location, *args, **kwargs)
        assert spec is not None and spec.loader is not None
        if name == "redline_common":
            orig_exec = spec.loader.exec_module

            def wrapped_exec(module):
                seen_during_exec.append(sys.modules.get(name) is module)
                return orig_exec(module)

            monkeypatch.setattr(spec.loader, "exec_module", wrapped_exec)
        return spec

    try:
        sys.modules["redline_common"] = None  # type: ignore[assignment]
        monkeypatch.setattr(importlib.util, "spec_from_file_location", spy_spec_from_file)
        loaded = api_mod._load_common()
        assert loaded is not None
        assert sys.modules.get("redline_common") is loaded
        assert seen_during_exec == [True], (
            "Expected sys.modules['redline_common'] = module BEFORE spec.loader.exec_module(module)"
        )
    finally:
        if saved is not None:
            sys.modules["redline_common"] = saved
        else:
            sys.modules.pop("redline_common", None)

    # Also verify exception during exec_module cleans up sys.modules["redline_common"]
    def failing_spec_from_file(name: str, location, *args, **kwargs):
        spec = orig_spec_from_file(name, location, *args, **kwargs)
        assert spec is not None and spec.loader is not None

        def boom_exec(module):
            assert sys.modules.get(name) is module
            raise RuntimeError("boom during exec_module")

        monkeypatch.setattr(spec.loader, "exec_module", boom_exec)
        return spec

    try:
        sys.modules.pop("redline_common", None)
        monkeypatch.setattr(importlib.util, "spec_from_file_location", failing_spec_from_file)
        with pytest.raises(RuntimeError, match="boom during exec_module"):
            api_mod._load_common()
        assert "redline_common" not in sys.modules
    finally:
        if saved is not None:
            sys.modules["redline_common"] = saved


def test_recent_swr_serves_stale_under_budget_without_discarding_cache_during_slow_refresh(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]
    common = redline_env["common"]
    doc3, _sc3 = redline_env["docs"][3]

    assert api_mod._RECENT_FRESH_TTL_S == 15.0
    assert api_mod._RECENT_SWR_SOFT_DEADLINE_S == 0.05

    clock = [2000.0]
    monkeypatch.setattr(api_mod, "_monotonic", lambda: clock[0])

    # 1. Prime cache (4 items)
    r1 = client.get("/recent")
    assert r1.status_code == 200
    assert len(r1.json()["items"]) == 4

    # 2. Expire fresh TTL and remove doc_3 so background refresh will compute 3 items
    doc3.unlink()
    clock[0] += api_mod._RECENT_FRESH_TTL_S + 30.0

    orig_list = common.list_recent_sidecars
    refresh_started = threading.Event()
    refresh_release = threading.Event()

    def _slow_list_recent(*args, **kwargs):
        refresh_started.set()
        refresh_release.wait(timeout=3.0)
        return orig_list(*args, **kwargs)

    monkeypatch.setattr(common, "list_recent_sidecars", _slow_list_recent)

    # Poll past TTL triggers background SWR refresh and returns stale cached 4-item payload in < 200ms
    t0 = time.perf_counter()
    r_stale = client.get("/recent")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert refresh_started.is_set()
    assert r_stale.status_code == 200
    assert elapsed_ms < 200.0, f"Expected SWR soft-deadline stale fallback <200ms, got {elapsed_ms:.2f}ms"
    assert len(r_stale.json()["items"]) == 4
    assert "stale" in r_stale.headers.get("x-cache", "").lower()
    assert len(api_mod._RECENT_RESPONSE_CACHE) >= 1, "Stale cache entry must never be discarded during refresh"

    # Follow-up poll while refresh is still running returns immediately (<50ms)
    t1 = time.perf_counter()
    r_stale_2 = client.get("/recent")
    elapsed_2_ms = (time.perf_counter() - t1) * 1000.0
    assert r_stale_2.status_code == 200
    assert elapsed_2_ms < 50.0, f"Expected immediate in-flight stale response <50ms, got {elapsed_2_ms:.2f}ms"
    assert len(r_stale_2.json()["items"]) == 4

    # Release refresh worker; subsequent GET /recent serves refreshed 3-item snapshot
    refresh_release.set()
    deadline = time.time() + 3.0
    while time.time() < deadline:
        if len(client.get("/recent").json()["items"]) == 3:
            break
        time.sleep(0.01)

    r_fresh = client.get("/recent")
    assert r_fresh.status_code == 200
    assert [Path(i["path"]).name for i in r_fresh.json()["items"]] == [
        "doc_2.md",
        "doc_1.md",
        "doc_0.md",
    ]


def test_router_creation_starts_background_prewarm_only_when_roots_exist(
    redline_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    api_mod = redline_env["api_mod"]

    # 1. When roots do NOT exist (unset or nonexistent directory), router creation does not pre-warm
    api_mod.invalidate_recent_cache()
    monkeypatch.setenv("REDLINE_WORKSPACE_ROOTS", str(tmp_path / "nonexistent_root"))
    api_mod.create_router()
    time.sleep(0.05)
    assert len(api_mod._RECENT_RESPONSE_CACHE) == 0

    # 2. When roots exist, router creation starts background pre-warm automatically
    common = redline_env["common"]
    monkeypatch.setenv("REDLINE_WORKSPACE_ROOTS", str(redline_env["workspace"]))
    api_mod.invalidate_recent_cache()
    assert len(api_mod._RECENT_RESPONSE_CACHE) == 0

    fresh_router = api_mod.create_router()
    deadline = time.time() + 3.0
    while time.time() < deadline:
        with api_mod._RECENT_CACHE_LOCK:
            entries = list(api_mod._RECENT_RESPONSE_CACHE.values())
        if entries and entries[0].snapshot is not None:
            break
        time.sleep(0.01)

    assert entries and entries[0].snapshot is not None

    # First GET /recent on mounted router hits pre-warmed cache with 0 list_recent_sidecars scans
    list_calls: list[int] = []
    orig_list = common.list_recent_sidecars
    monkeypatch.setattr(common, "list_recent_sidecars", lambda *a, **kw: list_calls.append(1) or orig_list(*a, **kw))

    prewarmed_app = FastAPI()
    prewarmed_app.include_router(fresh_router)
    prewarmed_client = TestClient(prewarmed_app)
    r_first = prewarmed_client.get("/recent")
    assert r_first.status_code == 200
    assert len(r_first.json()["items"]) == 4
    assert r_first.headers.get("x-cache") == "hit"
    assert list_calls == []


def test_typed_win64_io_counters_report_nonzero_reads(tmp_path: Path):
    if os.name != "nt":
        pytest.skip("Windows GetProcessIoCounters check")
    p = tmp_path / "probe.bin"
    p.write_bytes(b"z" * 65536)
    _ = p.read_bytes()
    ops, rb = _read_io_counters()
    assert ops > 0 and rb > 0


def test_cold_recent_exceeding_soft_budget_returns_warming_under_350ms_and_populates_in_background(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]
    common = redline_env["common"]

    assert api_mod._RECENT_COLD_SOFT_BUDGET_S == 0.15
    api_mod.shutdown_recent_cache(wait=True, timeout_s=2.0)
    api_mod.invalidate_recent_cache()

    orig_list = common.list_recent_sidecars
    cold_started = threading.Event()
    cold_release = threading.Event()

    def _slow_cold_list(*args, **kwargs):
        cold_started.set()
        cold_release.wait(timeout=3.0)
        return orig_list(*args, **kwargs)

    monkeypatch.setattr(common, "list_recent_sidecars", _slow_cold_list)

    t0 = time.perf_counter()
    r_warm = client.get("/recent")
    elapsed_s = time.perf_counter() - t0

    assert cold_started.is_set()
    assert r_warm.status_code == 200
    assert elapsed_s < 0.35, f"Expected cold soft-budget warming response < 0.35s, got {elapsed_s:.3f}s"
    assert r_warm.json() == {"items": [], "warming": True}
    assert r_warm.headers.get("x-cache") == "warming"
    assert "no-store" in r_warm.headers.get("cache-control", "").lower()
    assert "etag" not in r_warm.headers

    # Background collector keeps running and populates the real snapshot once released
    cold_release.set()
    deadline = time.time() + 3.0
    while time.time() < deadline:
        r_ready = client.get("/recent")
        if r_ready.headers.get("x-cache") == "hit":
            break
        time.sleep(0.01)

    assert r_ready.status_code == 200
    assert r_ready.headers.get("x-cache") == "hit"
    assert r_ready.headers.get("etag")
    assert len(r_ready.json()["items"]) == 4


def test_warm_recent_polls_skip_source_sig_stats_and_threadpool_within_interval(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]

    assert api_mod._RECENT_SIG_CHECK_INTERVAL_S == 5.0
    clock = [3000.0]
    monkeypatch.setattr(api_mod, "_monotonic", lambda: clock[0])

    r0 = client.get("/recent")
    assert r0.status_code == 200
    etag0 = r0.headers["etag"]

    sig_calls: list[int] = []
    tp_calls: list[int] = []
    orig_sig = api_mod._recent_source_sig
    orig_tp = api_mod.run_in_threadpool

    async def _spy_tp(func, *args, **kwargs):
        tp_calls.append(1)
        return await orig_tp(func, *args, **kwargs)

    monkeypatch.setattr(api_mod, "_recent_source_sig", lambda *a, **kw: sig_calls.append(1) or orig_sig(*a, **kw))
    monkeypatch.setattr(api_mod, "run_in_threadpool", _spy_tp)

    # Consecutive warm 200 & 304 polls within 5.0s perform 0 _recent_source_sig disk stats and 0 threadpool hops
    clock[0] += 1.0
    assert client.get("/recent").status_code == 200
    clock[0] += 1.0
    assert client.get("/recent", headers={"If-None-Match": etag0}).status_code == 304
    assert sig_calls == []
    assert tp_calls == []

    # Advancing clock >= _RECENT_SIG_CHECK_INTERVAL_S triggers a single offloaded _recent_source_sig recheck
    clock[0] += api_mod._RECENT_SIG_CHECK_INTERVAL_S
    assert client.get("/recent").status_code == 200
    assert len(sig_calls) == 1
    assert len(tp_calls) == 1


def test_module_level_router_decorator_and_single_route_registration(redline_env):
    api_mod = redline_env["api_mod"]
    source = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    for decorator in (
        '@router.get("/doc")',
        '@router.get("/annotations")',
        '@router.post("/annotations")',
        '@router.get("/recent")',
    ):
        assert decorator in source, f"Missing module-level decorator anchor: {decorator}"

    r1 = api_mod.create_router()
    r2 = api_mod.create_router()
    assert r1 is api_mod.router
    assert r2 is api_mod.router
    pairs = [
        (method, getattr(route, "path", ""))
        for route in api_mod.router.routes
        for method in sorted(getattr(route, "methods", ()))
    ]
    assert pairs == [
        ("GET", "/doc"),
        ("GET", "/annotations"),
        ("POST", "/annotations"),
        ("GET", "/recent"),
    ]


def test_scoped_session_cold_warming_ready_etag_304_and_genuine_empty(
    redline_env, monkeypatch: pytest.MonkeyPatch
):
    client: TestClient = redline_env["client"]
    api_mod = redline_env["api_mod"]
    common = redline_env["common"]

    api_mod.shutdown_recent_cache(wait=True, timeout_s=2.0)
    api_mod.invalidate_recent_cache()

    orig_list = common.list_recent_sidecars
    cold_started = threading.Event()
    cold_release = threading.Event()

    def _gated_scoped_list(*args, **kwargs):
        if not cold_release.is_set():
            cold_started.set()
            cold_release.wait(timeout=3.0)
        return orig_list(*args, **kwargs)

    monkeypatch.setattr(common, "list_recent_sidecars", _gated_scoped_list)

    # 1. Cold session-scoped discovery exceeding soft budget returns warming:true without ETag
    r_cold = client.get("/recent", params={"limit": 32, "session_id": "sess-1"})
    assert cold_started.is_set()
    assert r_cold.status_code == 200
    assert r_cold.json() == {"items": [], "warming": True}
    assert r_cold.headers.get("x-cache") == "warming"
    assert "no-store" in r_cold.headers.get("cache-control", "").lower()
    assert "etag" not in r_cold.headers

    # 2. Release background collector -> session-scoped hit returns only sess-1 docs without warming flag
    cold_release.set()
    r_ready = None
    deadline = time.time() + 3.0
    while time.time() < deadline:
        candidate = client.get("/recent", params={"limit": 32, "session_id": "sess-1"})
        if candidate.headers.get("x-cache") == "hit":
            r_ready = candidate
            break
        time.sleep(0.01)

    assert r_ready is not None
    assert r_ready.status_code == 200
    ready_body = r_ready.json()
    assert "warming" not in ready_body
    assert len(ready_body["items"]) == 2
    assert all(item.get("sessionId") == "sess-1" for item in ready_body["items"])
    scoped_etag = r_ready.headers.get("etag")
    assert scoped_etag

    # 3. Matching If-None-Match yields 304 Not Modified; foreign ETag yields 200
    r_304 = client.get(
        "/recent",
        params={"limit": 32, "session_id": "sess-1"},
        headers={"If-None-Match": scoped_etag},
    )
    assert r_304.status_code == 304
    assert r_304.content == b""
    assert r_304.headers.get("etag") == scoped_etag

    r_mismatch = client.get(
        "/recent",
        params={"limit": 32, "session_id": "sess-1"},
        headers={"If-None-Match": '"stale-etag"'},
    )
    assert r_mismatch.status_code == 200

    # 4. Session with zero documents completes to genuine {"items": []} (no warming flag) and supports 304
    r_empty = client.get("/recent", params={"limit": 32, "session_id": "sess-empty-none"})
    assert r_empty.status_code == 200
    empty_body = r_empty.json()
    assert empty_body == {"items": []}
    assert "warming" not in empty_body
    empty_etag = r_empty.headers.get("etag")
    assert empty_etag and empty_etag != scoped_etag

    r_empty_304 = client.get(
        "/recent",
        params={"limit": 32, "session_id": "sess-empty-none"},
        headers={"If-None-Match": empty_etag},
    )
    assert r_empty_304.status_code == 304
