"""Rate-limited client for the Replicant Space API.

All game traffic goes through here so one budget is shared by the poller, the
event ingester and every browser tab.
"""
from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from .config import Settings
from . import perf

log = logging.getLogger("rsweb.api")

READ_METHODS = {"GET", "HEAD"}
AWAY_RESERVE = 5    # requests per minute kept free for pages while nobody has the app open (RSClient.present)
PRESENT_S = 120.0   # a page request counts as someone being here for this long

# Paths the UI refuses to call: they would wipe the account or invalidate our token.
BLOCKED = [
    ("DELETE", "/accounts/me"),
    ("POST", "/accounts/recover"),
    ("POST", "/accounts"),
]


def own_limit(path: str) -> bool:
    """Endpoints with a rate limit separate from the global read / command buckets."""
    p = path.split("?")[0].rstrip("/")
    return p in ("/stars", "/feedback") or p.startswith("/accounts/webhook")


class ApiError(Exception):
    def __init__(self, status: int, message: str, body: Any = None):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message
        self.body = body


@dataclass
class Bucket:
    """At most `per_min` requests in any 60 s window. The game counts a rolling minute: a token bucket that started
    full and refilled at the same rate let through up to twice the limit in one minute (1.293.0)."""

    per_min: int
    blocked_until: float = 0.0
    recent: deque = field(default_factory=lambda: deque(maxlen=1000))   # monotonic send times, last minute

    def _prune(self, now: float) -> None:
        while self.recent and self.recent[0] <= now - 60:
            self.recent.popleft()

    def wait_time(self, reserve: int = 0) -> float:
        now = time.monotonic()
        if now < self.blocked_until:
            return self.blocked_until - now
        self._prune(now)
        room = max(1, self.per_min - reserve)
        if len(self.recent) < room:
            return 0.0
        # the send that has to leave the window before there's room again
        return max(0.05, self.recent[len(self.recent) - room] + 60 - now)

    def take(self) -> None:
        self.recent.append(time.monotonic())

    def used_last_minute(self) -> int:
        self._prune(time.monotonic())
        return len(self.recent)


class RSClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.http = httpx.AsyncClient(
            base_url=settings.api_base,
            headers={"Authorization": f"Bearer {settings.api_token}", "Accept": "application/json",
                     "User-Agent": "rsweb/1.0 (self-hosted client)"},
            timeout=httpx.Timeout(20.0, read=30.0),
            transport=transport,
        )
        self.get_bucket = Bucket(settings.get_per_min)
        self.act_bucket = Bucket(settings.act_per_min)
        self._lock = asyncio.Lock()
        # Last values reported by the server.
        self.server_remaining: dict[str, str] = {}
        self.unread_count: int | None = None
        self.last_error: str | None = None
        self.last_ok: float | None = None
        # called before each POST (main.py: components.before_print — a print's components are queued first)
        self.before_post: Any = None
        self.endpoint_blocked: dict[tuple[str, str], tuple[float, str, float]] = {}   # (method, path pattern) -> (until, since, seconds)
        self.vq: Any = None   # vqueue.VirtualQueue when the virtual print queue is on
        # 2.4.0 (Joe 2026-12-25: "my cap can apply only when I have a connection open"): whether someone is using the
        # app (main.py: a live page stream is open). Background requests leave the full reserve only then; with nobody
        # there they keep just AWAY_RESERVE free, so a page opened later still gets its first requests at once.
        self.present: Any = None
        self.last_foreground: float | None = None   # time.monotonic() of the last request made for a page or a click

    async def close(self) -> None:
        await self.http.aclose()

    @property
    def configured(self) -> bool:
        return bool(self.s.api_token)

    # --- budget ------------------------------------------------------------
    async def _acquire(self, method: str, background: bool) -> None:
        bucket = self.get_bucket if method in READ_METHODS else self.act_bucket
        reserve = 0
        if background:
            reserve = self.s.get_reserve if bucket is self.get_bucket else self.s.act_reserve
            if not self.someone_here():
                reserve = min(reserve, AWAY_RESERVE)
        else:
            self.last_foreground = time.monotonic()
        while True:
            async with self._lock:
                wait = bucket.wait_time(reserve)
                if wait <= 0:
                    bucket.take()
                    return
            await asyncio.sleep(min(wait, 5.0))

    def someone_here(self) -> bool:
        """A page is open (live stream) or a page or click asked the game in the last PRESENT_S."""
        if self.last_foreground is not None and time.monotonic() - self.last_foreground < PRESENT_S:
            return True
        try:
            return self.present is None or bool(self.present())
        except Exception:  # noqa: BLE001
            return True

    remote_status: dict | None = None   # the page process (RS_ROLE web): the core's figures, polled (main.py)

    def rate_status(self) -> dict:
        if self.remote_status is not None:
            return dict(self.remote_status.get("rate") or {})
        return {
            "endpoints_held": [{"method": m, "path": pth, "since": v[1], "seconds": round(v[2])}
                               for (m, pth), v in self.endpoint_blocked.items()],
            "get_used": self.get_bucket.used_last_minute(),
            "get_limit": 120,
            "act_used": self.act_bucket.used_last_minute(),
            "act_limit": 60,
            "server_remaining": self.server_remaining.get("remaining"),
            "blocked": max(0.0, max(self.get_bucket.blocked_until, self.act_bucket.blocked_until) - time.monotonic()),
            "unread": self.unread_count,
            "last_error": self.last_error,
        }

    # --- requests ------------------------------------------------------------
    @staticmethod
    def check_allowed(method: str, path: str) -> None:
        raw = urllib.parse.unquote(path.split("?")[0].split("#")[0])
        if any(seg in (".", "..") for seg in raw.split("/")):   # httpx resolves dot segments after this check
            raise ApiError(400, "paths with . or .. segments aren't sent")
        p = "/" + posixpath.normpath("/" + raw.lstrip("/")).lstrip("/").lower()
        if p.startswith("/v1/"):
            p = p[3:]
        for m, blocked in BLOCKED:
            if method.upper() == m and p.rstrip("/") == blocked.lower():
                raise ApiError(403, f"{m} {blocked} is blocked by this client for safety")

    async def request(self, method: str, path: str, *, params: dict | None = None, json_body: Any = None,
                      background: bool = False, retries: int = 2, components_done: bool = False,
                      raw: bool = False) -> Any:
        """`raw`: straight to the game, past the virtual print queue (vqueue.py, `self.vq`)."""
        method = method.upper()
        self.check_allowed(method, path)
        if self.remote_status is not None:   # the page process never asks the game: the core does (one budget)
            from .db import NeedsCore
            raise NeedsCore(f"game request {method} {path} in the page process")
        if not self.configured:
            raise ApiError(0, "No API token configured (set RS_API_TOKEN)")
        if method == "POST" and self.before_post and not components_done and not raw:
            await self.before_post(self, path, json_body)
        vq = None if raw else getattr(self, "vq", None)
        if vq is not None and method == "POST":
            kept = await vq.intercept(path, json_body)
            if kept is not None:
                return kept
        if vq is not None and method == "GET":
            return await vq.merge(path, await self.request(method, path, params=params, background=background,
                                                           retries=retries, raw=True))
        path = "/" + path.lstrip("/")
        if path.startswith("/v1/"):
            path = path[3:]
        attempt = 0
        pattern = (method, perf.path_pattern(path))
        until = self.endpoint_blocked.get(pattern)
        if until:
            if time.monotonic() < until[0]:
                raise ApiError(429, f"rate limited: this kind of request is refused for another {until[0] - time.monotonic():.0f} s",
                               {"retry": until[0] - time.monotonic()})
            del self.endpoint_blocked[pattern]
        while True:
            t_wait = time.perf_counter()
            await self._acquire(method, background)
            perf.note_budget_wait((time.perf_counter() - t_wait) * 1000)
            if method in READ_METHODS:
                perf.note_read(path)
            try:
                t0 = time.perf_counter()
                try:
                    resp = await self.http.request(method, path, params=params, json=json_body)
                finally:
                    perf.note_api((time.perf_counter() - t0) * 1000)
            except httpx.HTTPError as e:
                self.last_error = f"network: {e}"
                # a command that timed out may have been carried out: only resend reads, or writes that never left
                sent = not isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                if attempt >= retries or (method not in READ_METHODS and sent):
                    raise ApiError(0, f"network error: {e}") from e
                attempt += 1
                await asyncio.sleep(2 ** attempt)
                continue
            self._note_headers(resp)
            if resp.status_code == 429 and own_limit(path):
                # docs (rate-limits): the catalog (1/min), feedback (10/h) and webhook changes (12/h) have limits of
                # their own — a refusal there mustn't stall every other request in the bucket
                self.last_error = f"{path}: rate limited (its own limit)"
                raise ApiError(429, "rate limited", _safe_json(resp))
            if resp.status_code == 429:
                retry = retry_after(resp.headers.get("Retry-After"), 10.0)
                if retry > LONG_RETRY:
                    # a wait this long is one endpoint's own limit (an hourly one, say), not the shared per-minute
                    # budget: holding every read or every command for it stopped the whole engine for an hour
                    # (2026-11-13: one pass waited 3,630 s and prints sat). Only this kind of request waits it out.
                    self.endpoint_blocked[pattern] = (time.monotonic() + retry, now_text(), retry)
                    self.last_error = f"{method} {pattern[1]}: rate limited for {retry:.0f}s (its own limit)"
                    log.warning("429 on %s %s for %ss: only that kind of request is held", method, path, retry)
                    raise ApiError(429, f"rate limited for {retry:.0f} s", _safe_json(resp))
                bucket = self.get_bucket if method in READ_METHODS else self.act_bucket
                bucket.blocked_until = time.monotonic() + retry
                self.last_error = f"rate limited for {retry:.0f}s"
                log.warning("429 on %s %s, backing off %ss", method, path, retry)
                if attempt >= retries:
                    raise ApiError(429, "rate limited", _safe_json(resp))
                attempt += 1
                continue
            body = _safe_json(resp)
            if resp.status_code >= 400:
                msg = body.get("error") if isinstance(body, dict) else None
                self.last_error = f"{resp.status_code} {msg or resp.reason_phrase}"
                raise ApiError(resp.status_code, msg or resp.reason_phrase, body)
            self.last_ok = time.time()
            self.last_error = None
            return body

    def _note_headers(self, resp: httpx.Response) -> None:
        h = resp.headers
        if "X-RateLimit-Remaining" in h:
            self.server_remaining = {"remaining": h.get("X-RateLimit-Remaining"), "limit": h.get("X-RateLimit-Limit")}
        if "X-Replicant-Space-Unread-Count" in h:
            try:
                self.unread_count = int(h["X-Replicant-Space-Unread-Count"])
            except ValueError:
                pass

    async def get(self, path: str, background: bool = False, **params: Any) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        return await self.request("GET", path, params=params or None, background=background)

    async def post(self, path: str, body: Any = None, background: bool = False) -> Any:
        return await self.request("POST", path, json_body=body if body is not None else {}, background=background)

    async def paged(self, path: str, key: str, background: bool = True, limit: int = 50,
                    max_pages: int = 40, **params: Any) -> list:
        """Follow `next_cursor` until exhausted."""
        items: list = []
        cursor = None
        for _ in range(max_pages):
            body = await self.get(path, background=background, limit=limit, cursor=cursor, **params)
            items.extend((body or {}).get(key) or [])
            cursor = (body or {}).get("next_cursor")
            if not cursor:
                break
        return items

    # --- event stream -----------------------------------------------------------
    async def stream_events(self, cursor: str | None) -> AsyncIterator[dict]:
        """Yield parsed SSE events from /events/stream. Raises on disconnect."""
        headers = {"Accept": "text/event-stream"}
        if cursor:
            headers["Last-Event-ID"] = cursor
        params = {"cursor": cursor} if cursor else None
        await self._acquire("GET", background=True)
        timeout = httpx.Timeout(20.0, read=120.0)  # server sends keepalives
        async with self.http.stream("GET", "/events/stream", headers=headers, params=params,
                                    timeout=timeout) as resp:
            self._note_headers(resp)
            if resp.status_code == 429:
                retry = retry_after(resp.headers.get("Retry-After"), 30.0)
                raise ApiError(429, f"stream rate limited, retry in {retry}s", {"retry": retry})
            if resp.status_code >= 400:
                await resp.aread()
                raise ApiError(resp.status_code, f"stream refused: {resp.text[:200]}")
            async for ev in parse_sse(resp.aiter_lines()):
                yield ev


# devices a page on /devices, /devices/tags/{tag} and /replicants/{code}/devices: the game's max, 50 until v4.1.3
# (2026-12-22) raised it to 200, so a full device list (~3,100) takes 16 reads instead of 63
DEVICE_PAGE = 200
LONG_RETRY = 120.0   # a Retry-After beyond this is an endpoint's own limit: the shared budget isn't held for it


def now_text() -> str:
    from .db import now_iso
    return now_iso()


def retry_after(v: str | None, default: float) -> float:
    """Retry-After as seconds: a number, or an HTTP date (RFC 9110)."""
    if not v:
        return default
    try:
        return max(0.0, float(v))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone
        return max(0.0, (parsedate_to_datetime(v) - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return default


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[dict]:
    """Minimal SSE parser -> {'id','event','data'} with data JSON-decoded and merged."""
    ev_id, ev_name, data_lines = None, None, []
    async for raw in lines:
        line = raw.rstrip("\r")
        if line == "":
            if data_lines:
                data = "\n".join(data_lines)
                try:
                    obj = json.loads(data)
                except ValueError:
                    obj = {"raw": data}
                if not isinstance(obj, dict):
                    obj = {"raw": obj}
                if ev_id and not obj.get("id"):
                    obj["id"] = ev_id
                if ev_name and not obj.get("event"):
                    obj["event"] = ev_name
                yield obj
            ev_id, ev_name, data_lines = None, None, []
            continue
        if line.startswith(":"):
            continue  # keepalive comment
        field_, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field_ == "id":
            ev_id = value
        elif field_ == "event":
            ev_name = value
        elif field_ == "data":
            data_lines.append(value)


def _safe_json(resp: httpx.Response) -> Any:
    if resp.status_code == 204 or not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError:
        return {"raw": resp.text[:2000]}
