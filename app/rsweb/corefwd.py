"""The page process of a split server (2.3.0, RS_ROLE=web): pages are drawn here, everything else goes to the core.

The core process (RS_ROLE=core) runs the engine, the event stream, the polls, every game request and every database
write. This process draws pages from the same database, read-only, so a busy engine pass no longer shares a CPU core
and an event loop with the pages. A request is passed to the core when:
  - it can change something (any method but GET / HEAD), or it is a live stream or a diagnostics view of the core's
    own state (FORWARD_PREFIXES): sent there straight away;
  - a page turns out to need the core while it is drawn (it would write, or ask the game: db.NeedsCore): drawn again
    there, before anything was sent to the browser. perf counts these (`replays`), so the pages that do it often can be
    taught not to.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import Counter

import httpx

from .db import NeedsCore

log = logging.getLogger("rsweb.corefwd")

CORE_URL = os.environ.get("RS_CORE_URL", "http://127.0.0.1:8001").rstrip("/")
FORWARD_PREFIXES = ("/live/stream", "/diagnostics", "/mcp/", "/.well-known/", "/cockpit-engine", "/_core/")
HOP = {b"connection", b"keep-alive", b"transfer-encoding", b"te", b"trailer", b"upgrade", b"proxy-authorization",
       b"proxy-authenticate", b"host", b"content-length"}
STATUS_EVERY = 2.0   # seconds between reads of the core's status (rate budget, stream state) for page headers
replays: Counter = Counter()   # path -> pages drawn again in the core
forwarded: Counter = Counter()

_client: dict = {"c": None}


def client() -> httpx.AsyncClient:
    if _client["c"] is None:
        _client["c"] = httpx.AsyncClient(base_url=CORE_URL, timeout=httpx.Timeout(None, connect=10.0),
                                         limits=httpx.Limits(max_connections=64, max_keepalive_connections=16))
    return _client["c"]


LEARNED_MAX = 2000
learned: set[str] = set()   # paths that needed the core once (they ask the game): sent there at once from then on


def forwarded_now(scope: dict) -> bool:
    path = scope.get("path") or ""
    if scope.get("method") not in ("GET", "HEAD"):
        return True
    return path.startswith(FORWARD_PREFIXES) or (path.startswith("/cockpit/") and path.endswith("/stream")) \
        or path in learned


def _contains_needs_core(e: BaseException) -> bool:
    if isinstance(e, NeedsCore):
        return True
    subs = getattr(e, "exceptions", None)
    return bool(subs) and any(_contains_needs_core(x) for x in subs)


async def forward(scope: dict, receive, send, body: bytes | None = None) -> None:
    """Send the request to the core and stream its answer back as it comes (live streams included)."""
    if body is None:
        chunks = []
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body"):
                break
        body = b"".join(chunks)
    headers = [(k, v) for k, v in scope.get("headers") or [] if k.lower() not in HOP]
    client_ip = (scope.get("client") or ("", 0))[0]
    if client_ip and not any(k.lower() == b"x-forwarded-for" for k, _ in headers):
        headers.append((b"x-forwarded-for", client_ip.encode()))
    url = scope.get("raw_path") or scope["path"].encode()
    if isinstance(url, bytes):
        url = url.decode("latin-1")
    if scope.get("query_string"):
        url += "?" + scope["query_string"].decode("latin-1")
    req = client().build_request(scope["method"], url, headers=headers, content=body)
    try:
        resp = await client().send(req, stream=True)
    except httpx.HTTPError as e:
        log.warning("core unreachable for %s %s: %s", scope["method"], scope["path"], e)
        await send({"type": "http.response.start", "status": 503,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"retry-after", b"5")]})
        await send({"type": "http.response.body", "body": "The engine process is starting or restarting: try again "
                    "in a few seconds.".encode()})
        return
    try:
        await send({"type": "http.response.start", "status": resp.status_code,
                    "headers": [(k, v) for k, v in resp.headers.raw if k.lower() not in HOP]})
        async for chunk in resp.aiter_raw():
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})
    finally:
        await resp.aclose()


class CoreForward:
    """ASGI middleware of the page process (outermost): see the module notes."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if forwarded_now(scope):
            forwarded[scope.get("path") or ""] += 1
            if scope.get("method") == "POST" and str(scope.get("path", "")).startswith(("/fleets", "/loadouts")):
                from . import pagecache   # this process's kept plans are stale too (pagecache.ClearOnEdit)
                if scope.get("app") is not None:
                    pagecache.clear(scope["app"])
            try:
                return await forward(scope, receive, send)
            finally:   # the next read here takes in what that change wrote, so a page reloaded after it is current
                db = getattr(getattr(scope.get("app"), "state", None), "db", None)
                if db is not None and scope.get("method") not in ("GET", "HEAD"):
                    db._sync["at"] = 0.0
        started = False

        async def watch(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
            await send(msg)
        try:
            await self.app(scope, receive, watch)
        except BaseException as e:   # NeedsCore is a BaseException, so page code's `except Exception` lets it by
            if not _contains_needs_core(e) or started:
                if _contains_needs_core(e):
                    log.warning("%s needed the core after it began to answer", scope.get("path"))
                    return
                raise
            replays[scope.get("path") or ""] += 1
            if len(learned) < LEARNED_MAX:   # drawn once here for nothing is enough: next time straight to the core
                learned.add(scope.get("path") or "")
            if replays[scope.get("path") or ""] <= 3:
                log.info("drawn in the core: %s (%s)", scope.get("path"), next(
                    (str(x) for x in [e, *getattr(e, "exceptions", ())] if isinstance(x, NeedsCore)), "needs the core"))
            await forward(scope, receive, send, body=b"")


async def status_loop(app) -> None:
    """Keep the core's status (game request budget, event stream state, focus) for the page headers."""
    st = app.state
    while True:
        try:
            r = await client().get("/_core/status", timeout=5.0)
            if r.status_code == 200:
                data = r.json()
                st.api.remote_status = data
                st.worker.stream_state = data.get("stream_state") or "unknown"
                st.core_status = {**data, "at": time.time()}
        except Exception:  # noqa: BLE001
            st.worker.stream_state = "engine process unreachable"
        await asyncio.sleep(STATUS_EVERY)


async def wait_for_core(timeout: float = 1800.0) -> None:
    """The core opens (and if needed, migrates) the database first: the page process starts reading after it."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            r = await client().get("/healthz", timeout=5.0)
            if r.status_code == 200:
                return
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(1.0)
    log.warning("the core process didn't answer in %.0f s: starting anyway", timeout)


_handing: set = set()   # saves on their way to the core (a task nobody holds can be collected before it runs)
HAND_KEYS = {"loadout_audit", "missing_bps"}   # what pages save for others to read (POST /_core/kv takes only these)


async def kv_save(db, key: str, value) -> None:
    """A page's save of something it worked out for others to read (the connector's loadout audit, the Missing
    blueprints sightings). In the page process of a split server any write made the core draw the whole page again,
    so there it goes to the core in the background instead."""
    if getattr(db, "role", "") != "web":
        await db.kv_set(key, value)
        return
    from .db import detached_task

    async def send() -> None:
        try:
            await client().post("/_core/kv", json={"key": key, "value": value}, timeout=60.0)
        except Exception as e:  # noqa: BLE001
            log.info("save of %s not handed to the core: %s", key, e)
    t = detached_task(send(), f"save {key}")
    _handing.add(t)
    t.add_done_callback(_handing.discard)

