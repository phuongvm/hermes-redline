#!/usr/bin/env python3
"""Cross-surface extension parity and Windows-path regression check.

redline_common.py owns MD_EXT / CODE_EXT; desktop/plugin.js must mirror them exactly (same
order), and neither __init__.py nor dashboard/plugin_api.py may define its own extension literals.
"""
import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT_NAMES = {"MD_EXT", "CODE_EXT", "_MD_EXT", "_CODE_EXT"}


def _load_plugin_api():
    if "fastapi" not in sys.modules:
        fastapi = types.ModuleType("fastapi")

        class HTTPException(Exception):
            def __init__(self, status_code, detail=""):
                self.status_code = status_code
                self.detail = detail

        class APIRouter:
            def get(self, *_args, **_kwargs):
                def decorator(fn):
                    return fn

                return decorator

            def post(self, *_args, **_kwargs):
                return self.get(*_args, **_kwargs)

        fastapi.HTTPException = HTTPException
        fastapi.APIRouter = APIRouter
        fastapi.Query = lambda *_args, **_kwargs: None
        sys.modules["fastapi"] = fastapi

    spec = importlib.util.spec_from_file_location("redline_api", ROOT / "dashboard/plugin_api.py")
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    return api


def assigned_tuple(path: Path, name: str) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"{name} missing from {path}")


def js_extensions(name: str) -> tuple[str, ...]:
    js = (
        "const fs=require('fs');const s=fs.readFileSync(process.argv[1],'utf8');"
        "const m=s.match(new RegExp('const '+process.argv[2]+' = (\\\\[[\\\\s\\\\S]*?\\\\])'));"
        "if(!m)throw Error(process.argv[2]+' missing');"
        "console.log(JSON.stringify(Function('return '+m[1])()));"
    )
    out = subprocess.check_output(["node", "-e", js, str(ROOT / "desktop/plugin.js"), name], text=True)
    return tuple(json.loads(out))


def defines_extension_literals(path: Path) -> list[str]:
    """Module-level names that (re)define an extension set instead of importing it from redline_common."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in EXT_NAMES and isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
                    found.append(target.id)
    return found


def main() -> None:
    common_path = ROOT / "redline_common.py"
    md = assigned_tuple(common_path, "MD_EXT")
    code = assigned_tuple(common_path, "CODE_EXT")
    assert js_extensions("MD_EXT") == md, (js_extensions("MD_EXT"), md)
    assert js_extensions("CODE_EXT") == code, (js_extensions("CODE_EXT"), code)
    for rel in ("__init__.py", "dashboard/plugin_api.py"):
        dupes = defines_extension_literals(ROOT / rel)
        assert not dupes, f"{rel} must not define extension literals: {dupes}"

    spec = importlib.util.spec_from_file_location("redline_common_selfcheck", common_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.MD_EXT == md and module.CODE_EXT == code
    assert module.skip_auto_card_path(r"C:\Users\x\.hermes\cache\y.py")
    assert not module.skip_auto_card_path("/home/x/note.py")
    spec = importlib.util.spec_from_file_location("redline_check_hooks", ROOT / "__init__.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    api = _load_plugin_api()
    wp = api.wp
    wp.clear_agent_paths()

    old_cwd = os.getcwd()
    try:
        with tempfile.TemporaryDirectory() as workspace, ExitStack() as cleanup:
            cleanup.callback(os.chdir, old_cwd)
            ws = Path(workspace).resolve()
            os.environ["HERMES_HOME"] = str(ws / "home")
            project = ws / "Desktop" / "project"
            project.mkdir(parents=True)
            doc = project / "report.md"
            doc.write_text("# hello\n", encoding="utf-8")
            secret = project / "auth.json"
            secret.write_text("{}", encoding="utf-8")

            gateway_cwd = ws / "gateway"
            gateway_cwd.mkdir()
            os.chdir(gateway_cwd)
            os.environ.pop("REDLINE_WORKSPACE_ROOTS", None)
            os.environ.pop("REDLINE_INCLUDE_GATEWAY_CWD", None)
            os.environ.pop("REDLINE_ALLOW_SENSITIVE_PATHS", None)
            os.environ.pop("REDLINE_ALLOW_HERMES_HOME", None)
            for name in wp._HERMES_WORKSPACE_ENVS:
                os.environ.pop(name, None)
            wp.clear_agent_paths()

            try:
                api._resolve(str(doc))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected doc outside gateway cwd to be blocked before registration")

            # (1) the exact file the agent wrote is allowed for the writing session
            wp.register_agent_path(str(doc), "session-a")
            assert api._resolve(str(doc)) == doc
            assert wp.is_granted(Path(str(doc) + wp.SIDECAR_SUFFIX))

            # (2) a sibling in the same directory was never granted and stays denied
            sibling = project / "unrelated.md"
            sibling.write_text("# sibling\n", encoding="utf-8")
            assert not wp.is_granted(Path(str(sibling) + wp.SIDECAR_SUFFIX))
            try:
                api._resolve(str(sibling))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected an unregistered sibling to be blocked")

            # (3) the grant dies with its session
            wp.release_session("session-a")
            assert not wp.is_granted(doc)
            try:
                api._resolve(str(doc))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected access to be denied after the session ended")

            # (4) plugins.isolation: host — the hook's registry is in another process,
            # so grants do not cross; configured roots remain the way in.
            iso_spec = importlib.util.spec_from_file_location(
                "redline_workspace_policy_iso", ROOT / "dashboard/workspace_policy.py")
            assert iso_spec is not None and iso_spec.loader is not None
            isolated = importlib.util.module_from_spec(iso_spec)
            iso_spec.loader.exec_module(isolated)
            isolated.register_agent_path(str(doc), "session-host")
            assert not wp.is_granted(doc)
            try:
                api._resolve(str(doc))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected an isolated hook's grant not to reach the API")
            os.environ["REDLINE_WORKSPACE_ROOTS"] = str(project)
            assert api._resolve(str(doc)) == doc
            isolated.release_session("session-host")

            try:
                api._resolve(str(secret))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected sensitive path to be blocked")

            # (5) end to end: the hook's grant is honoured by the API in-process,
            # because both load the policy module under the same name.
            with tempfile.TemporaryDirectory(dir=ROOT) as wired_dir:
                wired = Path(wired_dir).resolve() / "wired.md"
                wired.write_text("# wired\n" + "text\n" * 60, encoding="utf-8")
                module._on_session_end("session-wired")
                wp.clear_agent_paths()
                try:
                    api._resolve(str(wired))
                except api.HTTPException as exc:
                    assert exc.status_code == 403
                else:
                    raise AssertionError("expected no access before the hook grants it")
                module._post_tool_call("write_file", {"path": str(wired)}, json.dumps({"bytes_written": wired.stat().st_size, "resolved_path": str(wired)}), session_id="session-wired", status="ok")
                assert api._resolve(str(wired)) == wired
                module._on_session_end("session-wired")
                try:
                    api._resolve(str(wired))
                except api.HTTPException as exc:
                    assert exc.status_code == 403
                else:
                    raise AssertionError("expected on_session_end to drop the hook grant")

            outside = ws / "outside" / "report.md"
            outside.parent.mkdir()
            outside.write_text("# x\n", encoding="utf-8")
            try:
                api._resolve(str(outside))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected path outside workspace to be blocked")

            link = project / "escape"
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside.parent), str(link))
            else:
                link.symlink_to(outside.parent, target_is_directory=True)
            try:
                api._resolve(str(link / outside.name))
            except api.HTTPException as exc:
                assert exc.status_code == 403
            else:
                raise AssertionError("expected symlink escape outside roots to be blocked")
            finally:
                link.rmdir() if os.name == "nt" else link.unlink()
                outside.unlink(missing_ok=True)

            os.environ.pop("REDLINE_WORKSPACE_ROOTS", None)
            os.environ["HERMES_WORKSPACE"] = str(project)
            wp.clear_agent_paths()
            assert api._resolve(str(doc)) == doc

            with tempfile.TemporaryDirectory(dir=ws) as hermes_dir:
                hh = Path(hermes_dir).resolve()
                os.environ["HERMES_HOME"] = str(hh)
                cfg = hh / "config.yaml"
                cfg.write_text("x: 1\n", encoding="utf-8")
                os.environ["REDLINE_WORKSPACE_ROOTS"] = str(hh)
                wp.clear_agent_paths()
                try:
                    api._resolve(str(cfg))
                except api.HTTPException as exc:
                    assert exc.status_code == 403
                else:
                    raise AssertionError("expected HERMES_HOME path to be blocked")
                os.environ["REDLINE_ALLOW_HERMES_HOME"] = "1"
                assert api._resolve(str(cfg)) == cfg
    finally:
        wp.clear_agent_paths()
        os.chdir(old_cwd)
    print("redline selfcheck: ok")


if __name__ == "__main__":
    main()
