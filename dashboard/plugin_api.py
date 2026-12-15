"""Redline backend: read Markdown/code files and persist annotation sidecars.

Mounted at /api/plugins/redline/ when the dashboard plugin is discovered.
Code files are lexed with Pygments (already in the gateway venv) into a flat
token list the desktop pane renders; any lexer failure degrades to plain text.

Extension sets, sidecar resolution and sidecar I/O live in ``redline_common`` (stdlib only).
``GET /doc`` and ``GET /annotations`` accept ``since_mtime`` (the ``mtimeNs`` of a previous
answer) and short-circuit to ``unchanged: true`` without reading or lexing anything.
"""
import errno
import hashlib
import importlib.util
import json
import os
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

try:
    from fastapi import Request, Response
except ImportError:  # stubbed fastapi inside scripts/selfcheck.py
    Request = Any  # type: ignore[misc,assignment]
    Response = None  # type: ignore[assignment]

_POLICY_MODULE = "redline_workspace_policy"
_wp_path = Path(__file__).resolve().with_name("workspace_policy.py")
wp = sys.modules.get(_POLICY_MODULE)
if wp is None:
    _wp_spec = importlib.util.spec_from_file_location(_POLICY_MODULE, _wp_path)
    assert _wp_spec is not None and _wp_spec.loader is not None
    wp = importlib.util.module_from_spec(_wp_spec)
    sys.modules[_POLICY_MODULE] = wp
    _wp_spec.loader.exec_module(wp)

try:  # Pygments ships in the gateway venv transitively (via rich/pytest); a
# minimal install may lack it — then code renders as plain text, never 500.
    from pygments import lex
    from pygments.lexers import TextLexer, get_lexer_for_filename
    from pygments.util import ClassNotFound
    _HAVE_PYGMENTS = True
except ImportError:
    _HAVE_PYGMENTS = False
    lex = TextLexer = get_lexer_for_filename = None
    ClassNotFound = Exception


def _load_common():
    """Load redline_common.py from the plugin root (this file lives in dashboard/)."""
    existing = sys.modules.get("redline_common")
    if existing is not None:
        return existing
    path = Path(__file__).resolve().parent.parent / "redline_common.py"
    spec = importlib.util.spec_from_file_location("redline_common", path)
    if spec is None or spec.loader is None:
        raise ImportError("redline_common.py not found beside the plugin")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("redline_common", module)
    spec.loader.exec_module(module)
    return sys.modules["redline_common"]


common = _load_common()

router = APIRouter()

MAX_BYTES = 1_000_000
# Comma- or OS-pathsep-separated extra workspace roots (expanded, resolved).
_WORKSPACE_ROOTS_ENV = wp._WORKSPACE_ROOTS_ENV
_INCLUDE_GATEWAY_CWD_ENV = wp._INCLUDE_GATEWAY_CWD_ENV
_ALLOW_HERMES_HOME_ENV = "REDLINE_ALLOW_HERMES_HOME"
_ALLOW_SENSITIVE_ENV = "REDLINE_ALLOW_SENSITIVE_PATHS"
_SENSITIVE_NAMES = frozenset(
    {
        ".env",
        "auth.json",
        "credentials.json",
        "secrets.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
MAX_TOKENS = 200_000

# Pygments token dotted name -> redline CSS class; walk prefixes so
# Token.Keyword.Constant -> Keyword, Token.Name.Function -> Name.Function.
# Unmapped types render plain.
_TOKEN_CLASS = {
    "Keyword": "kw", "Name.Function": "fn", "Name.Class": "typ",
    "String": "str", "Comment": "com", "Number": "num",
    "Operator": "op", "Name.Decorator": "dec",
}


def _token_class(ttype) -> str:
    s = str(ttype)  # canonical dotted name, e.g. Token.Literal.String.Doc
    for key, cls in _TOKEN_CLASS.items():
        if ("." + key + ".") in s or s.endswith("." + key):
            return cls
    return ""


def _tokens(p: Path, content: str) -> list:
    if not _HAVE_PYGMENTS:
        return []
    try:
        lexer = get_lexer_for_filename(p.name, text=content, stripnl=False,
                                        ensurenl=False, encoding="utf-8")
    except (ClassNotFound, Exception):
        lexer = TextLexer(stripnl=False, ensurenl=False)
    out = []
    try:
        for ttype, value in lex(content, lexer):
            cls = _token_class(ttype)
            if out and out[-1][0] == cls:
                out[-1][1] += value
            else:
                out.append([cls, value])
            if len(out) > MAX_TOKENS:
                return []  # pathological file: pane falls back to plain content
    except Exception:
        return []
    return out


def _truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _hermes_home() -> Path:
    return common.resolve_hermes_home().resolve()


def _workspace_roots() -> list[Path]:
    return wp.all_workspace_roots()


def _under_root(path: Path, root: Path) -> bool:
    return wp.under_root(path, root)


def _in_workspace(path: Path) -> bool:
    return wp.in_workspace(path)


def _under_hermes_home(path: Path) -> bool:
    home = _hermes_home()
    if _under_root(path, home):
        return True
    if home.parent.name.lower() == "profiles":
        return _under_root(path, home.parent.parent)
    return False


def _is_sensitive_path(path: Path) -> bool:
    name = path.name.lower()
    if name in _SENSITIVE_NAMES or name.startswith(".env."):
        return True
    if name.startswith("id_rsa") or name.startswith("id_dsa"):
        return True
    return name.endswith(_SENSITIVE_SUFFIXES)


def _assert_workspace_access(path: Path) -> None:
    if not _in_workspace(path):
        raise HTTPException(
            403,
            "path is outside redline workspace roots (re-deliver the file in the current "
            f"session, or set {_WORKSPACE_ROOTS_ENV})",
        )
    if _under_hermes_home(path) and not _truthy_env(_ALLOW_HERMES_HOME_ENV):
        raise HTTPException(403, "paths under HERMES_HOME are blocked by redline policy")
    if _is_sensitive_path(path) and not _truthy_env(_ALLOW_SENSITIVE_ENV):
        raise HTTPException(403, "sensitive path blocked by redline policy")


def _resolve(path: str) -> Path:
    # resolve() first: a symlink named .md must not smuggle a non-markdown target
    p = common.resolve_existing_file(os.path.expanduser(str(path).strip()))
    if p is None:  # also finds a file whose OpenSpec change was archived since it was recorded
        raise HTTPException(404, f"file not found: {path}")
    if p.suffix.lower() not in (common.MD_EXT + common.CODE_EXT):
        raise HTTPException(400, "redline reads Markdown and source files only")
    if not p.is_file():
        raise HTTPException(404, f"not a file: {p}")
    if p.stat().st_size > MAX_BYTES:
        raise HTTPException(413, "file too large for redline")
    _assert_workspace_access(p)
    return p


def _read_items(sc: Path) -> list:
    try:
        return common.read_sidecar_items(sc)
    except ValueError as exc:
        raise HTTPException(500, str(exc)) from exc


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns if path.is_file() else 0
    except OSError:
        return 0


def _mtime_unchanged(since_mtime: int | None, mtime_ns: int) -> bool:
    """True when ``since_mtime`` (the ``mtimeNs`` a client got earlier) still names ``mtime_ns``.

    ``st_mtime_ns`` needs 61 bits but a JavaScript client holds it as an IEEE-754 float64 (53-bit
    mantissa) and echoes back a rounded value (decimal-shortest, e.g. ...456800 for ...456789), so
    also accept a ``since_mtime`` that rounds to the same float64 as ``mtime_ns``, bounded to a
    1 ms distance so a real edit is never mistaken for float64 rounding noise.
    """
    if since_mtime is None:
        return False
    return since_mtime == mtime_ns or (
        mtime_ns > 0
        and since_mtime > 0
        and abs(since_mtime - mtime_ns) < 1_000_000
        and float(since_mtime) == float(mtime_ns)
    )


@router.get("/doc")
def read_doc(path: str = Query(...), since_mtime: int | None = Query(None)):
    p = _resolve(path)
    mtime_ns = p.stat().st_mtime_ns
    if _mtime_unchanged(since_mtime, mtime_ns):
        return {"path": str(p), "unchanged": True, "mtimeNs": mtime_ns}
    content = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    tokens = _tokens(p, content) if p.suffix.lower() in common.CODE_EXT else []
    return {"path": str(p), "unchanged": False, "mtimeNs": mtime_ns, "content": content, "tokens": tokens}


@router.get("/annotations")
def get_annotations(path: str = Query(...), since_mtime: int | None = Query(None)):
    p = _resolve(path)
    sc, storage = common.resolve_sidecar_for_read(p)
    mtime_ns = _mtime_ns(sc)
    base = {"mtimeNs": mtime_ns, "sidecarPath": str(sc), "storage": storage}
    if _mtime_unchanged(since_mtime, mtime_ns):
        return {"unchanged": True, **base}
    return {"unchanged": False, **base, "items": _read_items(sc) if sc.is_file() else []}


@router.post("/annotations")
def save_annotations(body: dict):
    items = body.get("items")
    if not isinstance(items, list):
        raise HTTPException(400, "items must be a list")
    if len(items) > 200 or len(json.dumps(items)) > 512_000:
        raise HTTPException(413, "too many/too large annotations")
    path = str(body.get("path", ""))
    try:
        p = _resolve(path)
        sc, storage = common.resolve_sidecar(p)
        session_id = str(body.get("sessionId") or body.get("session_id") or "").strip() or None
        with common.io.directory(p.parent) as parent, common.io.reader(parent, p.name) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise HTTPException(404, f"not a file: {p}")
            if info.st_size > MAX_BYTES:
                raise HTTPException(413, "file too large for redline")
            _assert_workspace_access(p)
            common.write_sidecar_atomic(sc, items, target_file=p, storage=storage,
                                        session_id=session_id, source_parent=parent)
        invalidate_recent_cache()
    except (NotImplementedError, AttributeError) as exc:
        raise HTTPException(501, "secure sidecar writes are unavailable on this platform") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, f"file not found: {path}") from exc
    except OSError as exc:
        if isinstance(exc, (PermissionError, NotADirectoryError)) or exc.errno == errno.ELOOP:
            raise HTTPException(403, f"cannot securely access file: {path}") from exc
        raise HTTPException(500, "could not save annotations") from exc
    return {"ok": True, "count": len(items), "sidecarPath": str(sc), "storage": storage, "mtimeNs": _mtime_ns(sc)}


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match or not etag:
        return False
    raw = if_none_match.strip()
    if not raw:
        return False
    if raw == "*":
        return True
    target = etag[2:] if etag.startswith("W/") else etag
    target_bare = target.strip('"')
    for token in raw.split(","):
        cand = token.strip()
        if not cand:
            continue
        if cand.startswith("W/"):
            cand = cand[2:].strip()
        if cand == target or cand.strip('"') == target_bare:
            return True
    return False


_RECENT_CACHE_TTL_S = 2.0
_RECENT_CACHE_MAX_ENTRIES = 128
_RECENT_CACHE_LOCK = threading.Lock()
_RECENT_CACHE_GEN = 0
_RECENT_RESPONSE_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any], bytes, str]] = {}


def _monotonic() -> float:
    return time.monotonic()


def invalidate_recent_cache() -> None:
    global _RECENT_CACHE_GEN
    with _RECENT_CACHE_LOCK:
        _RECENT_CACHE_GEN += 1
        _RECENT_RESPONSE_CACHE.clear()


def _recent_cache_key(home: Path, limit: int, session_id: str | None) -> tuple[Any, ...]:
    ann_dir_stat_sig = common._stat_sig(home / "redline" / "annotations")
    if session_id is not None:
        sid = common._clean_session_id(session_id)
        session_manifest_stat_sig = (
            common._stat_sig(common.session_manifest_path(sid, home)) if sid else (-1, -1)
        )
    else:
        session_manifest_stat_sig = (-1, -1)
    return (
        str(home),
        int(limit),
        session_id,
        os.environ.get("REDLINE_WORKSPACE_ROOTS", ""),
        os.environ.get("REDLINE_ALLOW_HERMES_HOME", ""),
        os.environ.get("REDLINE_ALLOW_SENSITIVE_PATHS", ""),
        wp.granted_paths(),
        ann_dir_stat_sig,
        session_manifest_stat_sig,
        os.environ.get("REDLINE_INCLUDE_GATEWAY_CWD", ""),
        tuple(os.environ.get(k, "") for k in wp._HERMES_WORKSPACE_ENVS),
        os.environ.get(common.MODE_ENV, ""),
        os.getcwd(),
    )


@router.get("/recent")
def recent(
    request: Request = None,  # type: ignore[assignment]
    limit: int = Query(12, ge=1, le=50),
    session_id: str | None = Query(None),
):
    eff_limit = int(limit) if isinstance(limit, int) else 12
    eff_session_id = session_id if (session_id is None or isinstance(session_id, str)) else None
    home = common.resolve_hermes_home()
    cache_key = _recent_cache_key(home, eff_limit, eff_session_id)
    now = _monotonic()

    cached_hit: tuple[dict[str, Any], bytes, str] | None = None
    with _RECENT_CACHE_LOCK:
        gen_before = _RECENT_CACHE_GEN
        entry = _RECENT_RESPONSE_CACHE.get(cache_key)
        if entry is not None:
            ts, cached_payload, cached_bytes, cached_etag = entry
            if 0.0 <= (now - ts) < _RECENT_CACHE_TTL_S:
                cached_hit = (cached_payload, cached_bytes, cached_etag)
            else:
                _RECENT_RESPONSE_CACHE.pop(cache_key, None)

    if cached_hit is not None:
        payload, body_bytes, etag = cached_hit
    else:
        rows = common.list_recent_sidecars(home, limit=eff_limit, session_id=eff_session_id)
        allowed = []
        for row in rows:
            try:
                _resolve(row["path"])
            except HTTPException:
                continue
            allowed.append(dict(row))
        payload = {"items": allowed}
        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = f'"{hashlib.sha256(body_bytes).hexdigest()[:32]}"'
        store_ts = _monotonic()
        with _RECENT_CACHE_LOCK:
            if _RECENT_CACHE_GEN == gen_before:
                if cache_key in _RECENT_RESPONSE_CACHE:
                    _RECENT_RESPONSE_CACHE.pop(cache_key, None)
                elif len(_RECENT_RESPONSE_CACHE) >= _RECENT_CACHE_MAX_ENTRIES:
                    expired_keys = [
                        k
                        for k, v in _RECENT_RESPONSE_CACHE.items()
                        if not (0.0 <= (store_ts - v[0]) < _RECENT_CACHE_TTL_S)
                    ]
                    for k in expired_keys:
                        _RECENT_RESPONSE_CACHE.pop(k, None)
                    if len(_RECENT_RESPONSE_CACHE) >= _RECENT_CACHE_MAX_ENTRIES:
                        _RECENT_RESPONSE_CACHE.pop(next(iter(_RECENT_RESPONSE_CACHE)), None)
                _RECENT_RESPONSE_CACHE[cache_key] = (store_ts, payload, body_bytes, etag)

    if Response is None:
        return {"items": [dict(r) for r in payload["items"]]}
    headers = getattr(request, "headers", None) if request is not None else None
    if_none_match = headers.get("if-none-match") if headers is not None else None
    if _etag_matches(if_none_match, etag):
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=body_bytes,
        status_code=200,
        media_type="application/json",
        headers={"ETag": etag},
    )
