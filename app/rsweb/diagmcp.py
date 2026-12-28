"""Diagnostics over MCP, so a Claude chat or thread can read the app's live state (Account › Claude connector).

Nothing here calls the game or changes anything: every tool reads the app's own store (the cached device list, jobs,
the automation log, notifications, saved game events, fleets, the last logistics pass, timings and the read budget).

claude.ai custom connectors sign in with OAuth, so the app is its own tiny OAuth server for one client:

  /mcp/<slug>                                         the MCP endpoint (Streamable HTTP, JSON answers only)
  /.well-known/oauth-protected-resource/mcp/<slug>    which authorization server guards it (also under /mcp/<slug>/…)
  /.well-known/oauth-authorization-server/mcp/<slug>  that server's endpoints (also under /mcp/<slug>/…)
  /mcp/<slug>/authorize                               hands out a one-time code (PKCE S256, known redirect URIs only)
  /mcp/<slug>/token                                   swaps the code (or a refresh token) for an access token

The client secret is made on the Account page, shown once and stored only as a SHA-256 hash. The authorize step asks
nothing (there's no Google sign-in on these paths): a code is worthless without the client secret and the PKCE verifier.
The secret itself also works as a plain bearer token (Claude Code: `--header "Authorization: Bearer <secret>"`).
Making a new secret or turning the connector off ends every token. The edit tools (diagedit.py) are listed and run only
while the owner allows edits on the same card (kv diag_mcp `edit`, off by default and on turning off). `<slug>` is the wallpaper slug (wallpaper.slug()).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit

KV = "diag_mcp"
PREFIX = "rsd_"
CLIENT_ID = "replicant-diagnostics"
ACCESS_TTL = 7 * 86400
REFRESH_TTL = 90 * 86400
CODE_TTL = 300
MAX_OUT = 120_000          # characters of JSON per tool answer; past that the answer is cut and says so
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "replicant-space-diagnostics"
# callbacks a code may go to: claude.ai / claude.com connectors, and local clients (Claude Code, the MCP inspector)
REDIRECT_HOSTS = {"claude.ai", "claude.com"}
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
# kv keys never readable through kv_get (secrets and key stores)
KV_HIDDEN = re.compile(r"token|secret|password|wallpaper|diag_mcp|api_key|apikey|credential", re.I)

_codes: dict[str, dict] = {}   # code hash -> {exp, challenge, redirect}: in memory, a restart just means signing in again


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# =====================================================================================
# key store
# =====================================================================================
def normalize(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"enabled": bool(raw.get("enabled")) and bool(raw.get("secret_hash")), "secret_hash": raw.get("secret_hash"),
            "edit": bool(raw.get("edit")),   # the edit tools (diagedit.py): off unless the owner allows them
            "created_at": raw.get("created_at"), "last_used": raw.get("last_used"),
            "tokens": [t for t in raw.get("tokens") or [] if isinstance(t, dict) and t.get("h") and (t.get("exp") or 0) > time.time()]}


def new_secret(st: dict) -> str:
    """A fresh client secret; every earlier token stops working."""
    secret = PREFIX + secrets.token_urlsafe(32)
    st.update(enabled=True, secret_hash=_hash(secret), created_at=_now(), last_used=None, tokens=[])
    return secret


def secret_ok(st: dict, presented: str | None) -> bool:
    return bool(st["enabled"] and presented and st["secret_hash"]
                and hmac.compare_digest(st["secret_hash"], _hash(presented.strip())))


def token_ok(st: dict, presented: str | None, kind: str = "access") -> bool:
    if not st["enabled"] or not presented:
        return False
    if kind == "access" and secret_ok(st, presented):
        return True
    h = _hash(presented.strip())
    return any(t.get("kind") == kind and hmac.compare_digest(t["h"], h) for t in st["tokens"])


def issue(st: dict) -> dict:
    """A new access + refresh token pair, kept as hashes in `st` (the caller saves it)."""
    access, refresh = PREFIX + "at_" + secrets.token_urlsafe(32), PREFIX + "rt_" + secrets.token_urlsafe(32)
    now = time.time()
    st["tokens"] = (st["tokens"] + [{"h": _hash(access), "kind": "access", "exp": now + ACCESS_TTL},
                                    {"h": _hash(refresh), "kind": "refresh", "exp": now + REFRESH_TTL}])[-40:]
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": refresh}


def drop_token(st: dict, presented: str) -> None:
    h = _hash(presented.strip())
    st["tokens"] = [t for t in st["tokens"] if t["h"] != h]


# =====================================================================================
# OAuth
# =====================================================================================
def redirect_ok(uri: str | None) -> bool:
    if not uri:
        return False
    try:
        u = urlsplit(uri)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme == "https" and host in REDIRECT_HOSTS and u.path == "/api/mcp/auth_callback":
        return True
    return u.scheme == "http" and host in LOCAL_HOSTS


def base(origin: str, slug: str) -> str:
    return f"{origin.rstrip('/')}/mcp/{slug}"


def resource_metadata(origin: str, slug: str) -> dict:
    b = base(origin, slug)
    return {"resource": b, "authorization_servers": [b], "bearer_methods_supported": ["header"],
            "resource_name": "Replicant Space diagnostics (read-only)"}


def server_metadata(origin: str, slug: str) -> dict:
    b = base(origin, slug)
    return {"issuer": b, "authorization_endpoint": f"{b}/authorize", "token_endpoint": f"{b}/token",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"]}


def authorize(params: dict) -> tuple[str | None, str | None]:
    """(redirect URL with a code, None) or (None, error text to show: a bad redirect URI is never followed)."""
    redirect = params.get("redirect_uri")
    if not redirect_ok(redirect):
        return None, "Unknown redirect URI."
    if params.get("client_id") != CLIENT_ID:
        return None, f"Unknown client. Use the client ID {CLIENT_ID}."

    def back(**q: str) -> str:
        if params.get("state"):
            q["state"] = params["state"]
        return redirect + ("&" if "?" in redirect else "?") + urlencode(q)

    if params.get("response_type") != "code":
        return back(error="unsupported_response_type"), None
    if not params.get("code_challenge") or (params.get("code_challenge_method") or "plain") != "S256":
        return back(error="invalid_request", error_description="PKCE S256 required"), None
    now = time.time()
    for k in [k for k, v in _codes.items() if v["exp"] < now]:
        _codes.pop(k, None)
    code = secrets.token_urlsafe(32)
    _codes[_hash(code)] = {"exp": now + CODE_TTL, "challenge": params["code_challenge"], "redirect": redirect}
    return back(code=code), None


def take_code(code: str | None, verifier: str | None, redirect: str | None) -> bool:
    rec = _codes.pop(_hash(code or ""), None)
    if not rec or rec["exp"] < time.time() or not verifier:
        return False
    if redirect and redirect != rec["redirect"]:
        return False
    calc = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(calc, rec["challenge"])


def client_creds(form: dict, auth_header: str | None) -> tuple[str | None, str | None]:
    if auth_header and auth_header.lower().startswith("basic "):
        try:
            cid, _, sec = base64.b64decode(auth_header[6:].strip()).decode().partition(":")
            from urllib.parse import unquote
            return unquote(cid), unquote(sec)
        except Exception:
            return None, None
    return form.get("client_id"), form.get("client_secret")


# =====================================================================================
# tools (read-only)
# =====================================================================================
def _s(v: Any) -> str:
    return str(v or "").lower()


def _lim(args: dict, default: int, top: int) -> int:
    try:
        return max(1, min(top, int(args.get("limit") or default)))
    except (TypeError, ValueError):
        return default


def _has(hay: Any, needle: str | None) -> bool:
    return not needle or needle.lower() in json.dumps(hay, default=str).lower()


def _prop(kind: str, desc: str, **extra: Any) -> dict:
    return {"type": kind, "description": desc, **extra}


LIMIT = _prop("integer", "Most rows to return.")
TOOLS: list[dict] = [
    {"name": "overview", "description": "App version, engine status, dry run, rules on/off, device counts by status, "
     "job counts by status and the game request budget. Start here.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "devices", "description": "Devices from the app's cached device list (refreshed about every 2 minutes), "
     "filtered. Give a code for one device in full.",
     "inputSchema": {"type": "object", "properties": {
         "code": _prop("string", "Device code (or a prefix)."), "type": _prop("string", "Device type, e.g. mining_drone."),
         "status": _prop("string", "Status contains, e.g. idle, travelling, mining."),
         "star": _prop("string", "Star system, e.g. FALQUORYX."), "location": _prop("string", "Location contains."),
         "tag": _prop("string", "Has this tag (exact), e.g. spare or fleet:<id>."),
         "fleet": _prop("string", "Fleet id or name: its members."), "text": _prop("string", "Anywhere in the record."),
         "fields": _prop("array", "Only these fields (default: a short summary; all fields when code is given).",
                         items={"type": "string"}),
         "limit": LIMIT}}},
    {"name": "jobs", "description": "Automation jobs (newest last), with their steps. Filter to one job, rule, device or fleet.",
     "inputSchema": {"type": "object", "properties": {
         "id": _prop("string", "Job id."), "rule": _prop("string", "Rule, e.g. logistics, fleets, loadouts."),
         "status": _prop("string", "e.g. running, failed, done, waiting."), "device": _prop("string", "Device code."),
         "text": _prop("string", "Anywhere in the job (title, meta, errors)."),
         "active": _prop("boolean", "Only jobs not finished."), "steps": _prop("boolean", "Include steps (default true)."),
         "limit": LIMIT}}},
    {"name": "automation_log", "description": "The automation log (last 300 lines), newest last.",
     "inputSchema": {"type": "object", "properties": {
         "rule": _prop("string", "Rule name."), "level": _prop("string", "info, warning or error."),
         "text": _prop("string", "Text contains."), "limit": LIMIT}}},
    {"name": "notifications", "description": "The app's notifications, newest first.",
     "inputSchema": {"type": "object", "properties": {
         "level": _prop("string", "error, warning, info, done …"), "unread": _prop("boolean", "Only unread."),
         "text": _prop("string", "Title or body contains."), "limit": LIMIT}}},
    {"name": "fleets", "description": "Fleets. Without a fleet: one line each. With a fleet id or name: the full record "
     "(mission, log, settings) and its members.",
     "inputSchema": {"type": "object", "properties": {
         "fleet": _prop("string", "Fleet id or name."), "members": _prop("boolean", "List members (default true with fleet).")}}},
    {"name": "logistics", "description": "The last logistics pass (requests, what it sent, what it couldn't do). Without a "
     "section: the section names and sizes.",
     "inputSchema": {"type": "object", "properties": {
         "section": _prop("string", "Section name from the list."), "text": _prop("string", "Keep list items containing this."),
         "limit": LIMIT}}},
    {"name": "game_events", "description": "Saved game events (the app keeps them beyond the game's window), newest first.",
     "inputSchema": {"type": "object", "properties": {
         "event": _prop("string", "Event name or prefix, e.g. travel. or system.impact_warning."),
         "device": _prop("string", "Device code."), "star": _prop("string", "Star."), "location": _prop("string", "Location."),
         "category": _prop("string", "Category, e.g. ami."), "since": _prop("string", "ISO time."),
         "text": _prop("string", "Payload contains."), "limit": LIMIT}}},
    {"name": "actions", "description": "The last commands sent to the game (by you or the automations) and the answers.",
     "inputSchema": {"type": "object", "properties": {
         "path": _prop("string", "Path contains, e.g. a device code."), "by": _prop("string", "automation or you."),
         "failed": _prop("boolean", "Only answers with status 400 or more."), "limit": LIMIT}}},
    {"name": "performance", "description": "Server timings: slow requests, engine stage timings, lock waits, loop lag, "
     "storage sizes, and the game read budget (requests per minute, held endpoints, reads by path). While the engine "
     "has been busy over 2 min, also `waits`: where every task waits and the statement each database thread runs. `stall_dumps`: the same "
     "for the last 6 stalls since the app started.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "stars", "description": "The star catalog, filtered: name, region, position and distance. For picking "
     "places: stars near another star or a point, in a region, without your devices, and spread apart.",
     "inputSchema": {"type": "object", "properties": {
         "region": _prop("string", "Region (delta, gamma, beta, alpha, solzone; none for stars without one)."),
         "near": _prop("string", "A star name or x,y,z: distances are from here, nearest first."),
         "within": _prop("number", "Only stars at most this many ly from near."),
         "beyond": _prop("number", "Only stars at least this many ly from near."),
         "unclaimed": _prop("boolean", "Only systems where you have no device."),
         "spacing": _prop("number", "Keep each star at least this many ly from the ones already listed."),
         "text": _prop("string", "Name contains."), "limit": LIMIT}}},
    {"name": "kv_keys", "description": "The app's stored values (key, size, last update), for kv_get.",
     "inputSchema": {"type": "object", "properties": {"text": _prop("string", "Key contains.")}}},
    {"name": "kv_get", "description": "One stored value, optionally one part of it by a dotted path (list items by "
     "number). Secrets and key stores are never shown. For a big value, pick entries with `keys`, filter with `match`, "
     "or ask for `count_only`, rather than reading it whole.",
     "inputSchema": {"type": "object", "required": ["key"], "properties": {
         "key": _prop("string", "Key, from kv_keys."), "path": _prop("string", "e.g. requests.3 or radii.FALQUORYX."),
         "keys": _prop("array", "Dictionary entries to return by exact key (missing ones listed apart).",
                       items={"type": "string"}),
         "match": _prop("string", "Keep dictionary entries whose key contains this, or list items containing it."),
         "count_only": _prop("boolean", "Only the number of entries (after keys/match), no values."),
         "keys_only": _prop("boolean", "Dictionary keys only, no values."),
         "limit": _prop("integer", "Most entries to return (default 200).")}}},
    {"name": "survey_status", "description": "Survey coverage, by auto-scout's own test (scanned, every body but the "
     "belts surveyed, no life rescan pending). With home: the unsurveyed systems around it (count, 5-ly bands, the "
     "nearest one, how many observatories found in the last day and week), within its scouting radius by default. "
     "With stars: each one's state.",
     "inputSchema": {"type": "object", "properties": {
         "home": _prop("string", "A star, usually a fleet home such as FALQUORYX."),
         "within": _prop("number", "Only systems at most this many ly from home (default: its scouting radius)."),
         "beyond": _prop("number", "Only systems at least this many ly from home."),
         "stars": _prop("array", "Stars to report one by one.", items={"type": "string"}),
         "limit": _prop("integer", "Most unsurveyed systems to list, nearest first (default 50).")}}},
]
TOOL_NAMES = {t["name"] for t in TOOLS}
for _t in TOOLS:
    _t["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


DEVICE_SUMMARY = ("device_code", "name", "device_type", "status", "location", "tags", "controller", "in_control_range")


def _dev_view(d: dict, fields: list[str] | None, full: bool) -> dict:
    if full and not fields:
        return d
    keep = fields or DEVICE_SUMMARY
    return {k: d.get(k) for k in keep if k in d}


async def _devices(db) -> list[dict]:
    return [d for d in await db.kv_get("devices", []) or [] if isinstance(d, dict)]


def _xyz(v: Any) -> tuple[float, float, float] | None:
    p = v.get("position") if isinstance(v, dict) else None
    try:
        return (float(p["x"]), float(p["y"]), float(p["z"])) if isinstance(p, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def star_query(stars: list[dict], devs: list[dict], args: dict) -> dict:
    """The `stars` tool: catalog rows filtered by region, distance from a star or point, your presence, and spacing."""
    mine = Counter(_s(d.get("location")).split("-")[0] for d in devs if d.get("location"))
    byname = {_s(s.get("designation")): s for s in stars if isinstance(s, dict)}
    ref = None
    near = str(args.get("near") or "").strip()
    if near:
        parts = near.split(",")
        try:
            ref = tuple(float(x) for x in parts) if len(parts) == 3 else _xyz(byname.get(_s(near)))
        except ValueError:
            ref = None
        if ref is None:
            return {"error": f"no star or point {near!r}"}
    region = _s(args.get("region"))
    lo, hi = args.get("beyond"), args.get("within")
    rows = []
    for name, st in byname.items():
        pos = _xyz(st)
        if pos is None:
            continue
        reg = _s(st.get("region")) or "none"
        if region and reg != region:
            continue
        if args.get("unclaimed") and mine.get(name):
            continue
        if args.get("text") and _s(args["text"]) not in name:
            continue
        ly = sum((a - b) ** 2 for a, b in zip(pos, ref)) ** 0.5 if ref else None
        if ly is not None and ((hi is not None and ly > float(hi)) or (lo is not None and ly < float(lo))):
            continue
        rows.append((ly if ly is not None else 0.0, name, reg, pos, str(st.get("designation"))))
    rows.sort(key=lambda r: (r[0], r[1]))
    gap = float(args.get("spacing") or 0)
    lim = _lim(args, 100, 2000)
    out, kept = [], []
    for ly, name, reg, pos, label in rows:
        if gap and any(sum((a - b) ** 2 for a, b in zip(pos, k)) ** 0.5 < gap for k in kept):
            continue
        kept.append(pos)
        out.append({"name": label, "region": reg, "pos": [round(c, 1) for c in pos],
                    **({"ly": round(ly, 1)} if ref else {}), **({"yours": mine[name]} if mine.get(name) else {})})
        if len(out) >= lim:
            break
    return {"matched": len(rows), "shown": len(out), "stars": out}


def _find_fleet(items: list[dict], key: str | None) -> dict | None:
    k = _s(key)
    return next((f for f in items if _s(f.get("id")) == k), None) or next((f for f in items if _s(f.get("name")) == k), None) \
        or next((f for f in items if k and k in _s(f.get("name"))), None)


async def call(app, name: str, args: dict) -> Any:
    db = app.state.db
    eng = app.state.worker.automations
    if name == "overview":
        from . import version as ver
        settings = await eng.settings()
        devs = await _devices(db)
        jobs = await eng.jobs()
        unread = await db.fetchone("SELECT COUNT(*) AS n FROM notifications WHERE read=0")
        return {"version": ver.VERSION, "run": ver.RUN_ID, "now": _now(),
                "engine": {**eng.engine_status(), **(await db.kv_get("engine_tick", {}) or {})},
                "dry_run": settings.get("dry_run"),
                "rules": {k: bool((v or {}).get("enabled")) if isinstance(v, dict) else v
                          for k, v in (settings.get("rules") or {}).items()},
                "devices": {"total": len(devs), "by_status": dict(Counter(str(d.get("status")) for d in devs).most_common()),
                            "by_type": dict(Counter(str(d.get("device_type")) for d in devs).most_common(25))},
                "jobs": dict(Counter(str(j.get("status")) for j in jobs)), "unread_notifications": (unread or {}).get("n"),
                "fleets": len(await eng.fleets()), "game_budget": app.state.api.rate_status()}
    if name == "devices":
        devs = await _devices(db)
        if args.get("fleet"):
            from . import fleets as fl
            f = _find_fleet(await eng.fleets(), args["fleet"])
            if not f:
                return {"error": f"no fleet {args['fleet']!r}"}
            devs = fl.members(f, devs)
        code, star = _s(args.get("code")), _s(args.get("star"))
        out = [d for d in devs
               if (not code or _s(d.get("device_code")).startswith(code))
               and (not args.get("type") or _s(d.get("device_type")) == _s(args["type"]))
               and (not args.get("status") or _s(args["status"]) in _s(d.get("status")))
               and (not star or _s(d.get("location")).split("-")[0] == star)
               and (not args.get("location") or _s(args["location"]) in _s(d.get("location")))
               and (not args.get("tag") or args["tag"] in (d.get("tags") or []))
               and _has(d, args.get("text"))]
        lim = _lim(args, 50, 1000)
        return {"count": len(out), "shown": min(lim, len(out)),
                "devices": [_dev_view(d, args.get("fields"), bool(code)) for d in out[:lim]]}
    if name == "jobs":
        jobs = await eng.jobs()
        out = [j for j in jobs
               if (not args.get("id") or str(j.get("id")) == str(args["id"]))
               and (not args.get("rule") or _s(j.get("rule")) == _s(args["rule"]))
               and (not args.get("status") or _s(j.get("status")) == _s(args["status"]))
               and (not args.get("device") or _has([j.get("device"), j.get("meta"), j.get("steps")], args["device"]))
               and (not args.get("active") or not j.get("finished_at"))
               and _has(j, args.get("text"))]
        lim = _lim(args, 20, 200)
        steps = args.get("steps", True)
        return {"count": len(out), "jobs": [j if steps else {k: v for k, v in j.items() if k != "steps"} for j in out[-lim:]]}
    if name == "automation_log":
        log = await db.kv_get("automation_log", []) or []
        out = [e for e in log if (not args.get("rule") or _s(e.get("rule")) == _s(args["rule"]))
               and (not args.get("level") or _s(e.get("level")) == _s(args["level"]))
               and (not args.get("text") or _s(args["text"]) in _s(e.get("text")))]
        return {"count": len(out), "log": out[-_lim(args, 100, 300):]}
    if name == "notifications":
        sql, p = "SELECT id, level, title, body, link, created_at, read FROM notifications WHERE 1=1", []
        if args.get("level"):
            sql += " AND level=?"; p.append(args["level"])
        if args.get("unread"):
            sql += " AND read=0"
        if args.get("text"):
            sql += " AND (title LIKE ? OR body LIKE ?)"; p += [f"%{args['text']}%"] * 2
        sql += " ORDER BY id DESC LIMIT ?"; p.append(_lim(args, 50, 500))
        return {"notifications": await db.fetchall(sql, p)}
    if name == "fleets":
        items = await eng.fleets()
        if not args.get("fleet"):
            return {"fleets": [{"id": f.get("id"), "name": f.get("name"), "role": f.get("role"), "home": f.get("home"),
                                "station": bool(f.get("station")), "mission": (f.get("mission") or {}).get("status"),
                                "phase": (f.get("mission") or {}).get("phase")} for f in items]}
        f = _find_fleet(items, args["fleet"])
        if not f:
            return {"error": f"no fleet {args['fleet']!r}", "fleets": [f.get("name") for f in items]}
        out: dict = {"fleet": f}
        if args.get("members", True):
            from . import fleets as fl
            out["members"] = [_dev_view(d, None, False) for d in fl.members(f, await _devices(db))]
        return out
    if name == "logistics":
        st = {k: v for k, v in (await db.kv_get("logistics_state", {}) or {}).items() if k != "fleet_devices"}
        sec = args.get("section")
        if not sec:
            return {"sections": {k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in st.items()}}
        if sec not in st:
            return {"error": f"no section {sec!r}", "sections": sorted(st)}
        v = st[sec]
        lim = _lim(args, 100, 2000)
        if isinstance(v, list):
            v = [x for x in v if _has(x, args.get("text"))]
            return {"count": len(v), sec: v[:lim]}
        if isinstance(v, dict):
            items = [(k, x) for k, x in v.items() if _has([k, x], args.get("text"))]
            return {"count": len(items), sec: dict(items[:lim])}
        return {sec: v}
    if name == "game_events":
        sql = ("SELECT seq, event, category, device_code, device_type, star, location, payload, created_at "
               "FROM events WHERE 1=1")
        p: list = []
        if args.get("event"):   # a prefix as a range on the event index (LIKE can't use it: a scan of the whole table)
            ev = args["event"]
            sql += " AND event >= ? AND event < ?"; p += [ev, ev[:-1] + chr(ord(ev[-1]) + 1)]
        for k, col in (("device", "device_code"), ("star", "star"), ("location", "location"), ("category", "category")):
            if args.get(k):
                sql += f" AND {col}=?"; p.append(args[k].upper() if k != "category" else args[k])
        if args.get("since"):   # bounded through the arrival index (created_at has none); an event arrives after it's made
            sql += (" AND seq >= (SELECT seq FROM events WHERE received_at >= ? ORDER BY received_at LIMIT 1)"
                    " AND created_at>=?"); p += [args["since"], args["since"]]
        if args.get("text"):
            sql += " AND payload LIKE ?"; p.append(f"%{args['text']}%")
        sql += " ORDER BY seq DESC LIMIT ?"; p.append(_lim(args, 50, 500))
        # on a connection of its own: a rare match still reads far back, and on the shared readers that search held one
        # for 22 min on 2026-12-25 while pages and the engine queued behind it
        rows = (await db.side_fetchall([(sql, tuple(p))]))[0]
        for r in rows:
            try:
                r["payload"] = json.loads(r["payload"]) if r.get("payload") else None
            except ValueError:
                pass
        return {"events": rows}
    if name == "actions":
        sql, p = "SELECT at, user, method, path, body, status, response FROM actions WHERE 1=1", []
        if args.get("path"):
            sql += " AND path LIKE ?"; p.append(f"%{args['path']}%")
        if args.get("by") == "automation":
            sql += " AND user='automation'"
        elif args.get("by") == "you":
            sql += " AND user<>'automation'"
        if args.get("failed"):
            sql += " AND status>=400"
        sql += " ORDER BY id DESC LIMIT ?"; p.append(_lim(args, 40, 300))
        rows = await db.fetchall(sql, p)
        return {"actions": [{**r, "user": "automation" if r["user"] == "automation" else "you",
                             "response": (r.get("response") or "")[:600]} for r in rows]}
    if name == "performance":
        from . import perf
        out = {"perf": await perf.report(db), "game_budget": app.state.api.rate_status(), "reads": perf.reads_report()}
        if eng.lock.held_for() > 120:   # a stall: where each task waits and what each database thread runs, live
            out["waits"] = perf.wait_dump().splitlines()
        if perf.stall_dumps():   # the last stalls' dumps (newest last), kept since the app started
            out["stall_dumps"] = perf.stall_dumps()
        return out
    if name == "stars":
        cat = await db.kv_view("stars", {}) or {}
        return star_query(cat.get("stars") or [] if isinstance(cat, dict) else [], await _devices(db), args)
    if name == "kv_keys":
        rows, = await db.side_fetchall([(   # values stored by row (devices, kv_rows dictionaries) count their rows
            "SELECT kv.key, LENGTH(kv.value) + COALESCE(r.n, 0) AS size, kv.updated_at FROM kv LEFT JOIN "
            "(SELECT key, SUM(LENGTH(data)) AS n FROM kv_rows GROUP BY key UNION ALL "
            " SELECT key, SUM(LENGTH(data)) FROM device_rows GROUP BY key) r ON r.key = kv.key ORDER BY kv.key", ())])
        return {"keys": [r for r in rows if not KV_HIDDEN.search(r["key"])
                         and (not args.get("text") or _s(args["text"]) in _s(r["key"]))]}
    if name == "kv_get":
        key = str(args.get("key") or "")
        if not key or KV_HIDDEN.search(key):
            return {"error": "not readable"}
        v = await db.kv_get(key, None)
        for part in [x for x in str(args.get("path") or "").split(".") if x]:
            if isinstance(v, list) and part.lstrip("-").isdigit() and -len(v) <= int(part) < len(v):
                v = v[int(part)]
            elif isinstance(v, dict) and part in v:
                v = v[part]
            else:
                return {"error": f"no {part!r} in path", "keys": sorted(v)[:200] if isinstance(v, dict) else None}
        return kv_pick(key, v, args)
    if name == "survey_status":
        return await survey_status(eng, args)
    return {"error": f"unknown tool {name}"}


def kv_pick(key: str, v: Any, args: dict) -> dict:
    """kv_get's answer: the value, or the entries `keys` / `match` pick from it, or only their count."""
    lim = _lim(args, 200, 5000)
    wanted, match = args.get("keys"), _s(args.get("match"))
    if not (wanted or match or args.get("count_only") or args.get("keys_only")):
        return {"key": key, "value": v}
    if isinstance(v, dict):
        if wanted:
            names = [str(k) for k in wanted]
            items = [(k, v[k]) for k in names if k in v]
            missing = [k for k in names if k not in v]
        else:
            items, missing = list(v.items()), []
        if match:
            items = [(k, x) for k, x in items if match in _s(k)]
        out: dict = {"key": key, "count": len(items)}
        if missing:
            out["missing"] = missing
        if args.get("count_only"):
            return out
        if args.get("keys_only"):
            return {**out, "keys": [k for k, _ in items[:lim]]}
        return {**out, "value": dict(items[:lim])}
    if isinstance(v, list):
        items = [x for x in v if _has(x, match or None)]
        if args.get("count_only"):
            return {"key": key, "count": len(items)}
        return {"key": key, "count": len(items), "value": items[:lim]}
    return {"key": key, "value": v}


async def survey_status(eng, args: dict) -> dict:
    """survey_status: coverage around a home, or per star, by auto-scout's own test (Automations.survey_done_test)."""
    import asyncio
    import math
    from .census import observatory_stars
    _, _, xyz = await eng.scout_positions()
    done = await eng.survey_done_test()
    ami = await eng.db.kv_get("ami_surveyed", {}) or {}
    found, _ = await observatory_stars(eng.db)
    home = str(args.get("home") or "").strip().upper()
    if home and not xyz.get(home):
        return {"error": f"{home} has no position in the star catalog"}
    hxyz = xyz.get(home) if home else None
    out: dict = {}
    if args.get("stars"):
        rows = []
        for st in [str(x).strip().upper() for x in args["stars"]][:500]:
            r: dict = {"star": st, "surveyed": done(st), "ami_surveyed": ami.get(st)}
            if hxyz and xyz.get(st):
                r["ly"] = round(math.dist(hxyz, xyz[st]), 1)
            if st in found:
                r["found_at"] = found[st].get("found_at")
            if not xyz.get(st):
                r["unknown"] = True
            rows.append(r)
        out["stars"] = rows
    if not home:
        return out or {"error": "give home or stars"}
    radius = float((await eng.db.kv_get("scout_radii", {}) or {}).get(home) or eng.SCOUT_RADIUS_LY)
    within = float(args.get("within") or radius)
    beyond = float(args.get("beyond") or 0)
    now = datetime.now(timezone.utc)
    day, week = (now - timedelta(days=1)).isoformat(), (now - timedelta(days=7)).isoformat()

    def tally() -> dict:   # every catalog star: a pure loop over local copies, so it runs in a thread
        bands: dict[int, list[int]] = {}
        todo: list[tuple[float, str]] = []
        for st, p in xyz.items():
            if p is None:
                continue
            d = math.dist(p, hxyz)
            if d > within or d < beyond:
                continue
            b = bands.setdefault(int(d // 5) * 5, [0, 0])
            b[1] += 1
            if not done(st):
                b[0] += 1
                todo.append((d, st))
        todo.sort()
        new_day = sum(1 for _, st in todo if str((found.get(st) or {}).get("found_at") or "") >= day)
        new_week = sum(1 for _, st in todo if str((found.get(st) or {}).get("found_at") or "") >= week)
        return {"home": home, "scout_radius": radius, "within": within, "beyond": beyond,
                "systems": sum(b[1] for b in bands.values()), "unsurveyed": len(todo),
                "unsurveyed_found_last_day": new_day, "unsurveyed_found_last_week": new_week,
                "nearest_unsurveyed_ly": round(todo[0][0], 1) if todo else None,
                "bands": {f"{k}-{k + 5} ly": {"unsurveyed": v[0], "systems": v[1]} for k, v in sorted(bands.items())},
                "list": [{"star": st, "ly": round(d, 1), **({"found_at": found[st].get("found_at")} if st in found else {})}
                         for d, st in todo[:_lim(args, 50, 1000)]]}
    return {**out, **(await asyncio.to_thread(tally))}


def dump(v: Any) -> str:
    s = json.dumps(v, default=str, separators=(",", ":"))
    if len(s) > MAX_OUT:
        s = s[:MAX_OUT] + f"\n…cut at {MAX_OUT} of {len(s)} characters: narrow the filters or lower limit."
    return s


async def rpc(app, msg: Any, edit: bool = False) -> dict | None:
    """One JSON-RPC message → its answer (None for a notification). `edit`: the owner allowed the edit tools."""
    from . import diagedit
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if "id" not in msg:
        return None

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        from . import version as ver
        want = params.get("protocolVersion")
        return ok({"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": SERVER_NAME, "version": ver.VERSION},
                   "instructions": ("View of a Replicant Space web client's live state (no game calls). "
                                    + ("The owner allowed edits: fleet_settings, fleet_recall and confirm_trip do "
                                       "what the Fleets page and the trip Confirm button do. Change only what the owner "
                                       "asked for. " if edit else
                                       "Read-only: no commands, no settings. ")
                                    + "Start with overview; filter devices, jobs and fleets rather than listing "
                                      "everything.")})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS + (diagedit.TOOLS if edit else [])})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name in diagedit.TOOL_NAMES and not edit:
            return ok({"content": [{"type": "text", "text": "Edits are off: the owner can allow them on Account › "
                                                            "Claude connector."}], "isError": True})
        if name not in TOOL_NAMES | diagedit.TOOL_NAMES:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool {name}"}}
        try:
            fn = diagedit.call if name in diagedit.TOOL_NAMES else call
            out = await fn(app, name, args if isinstance(args, dict) else {})
            return ok({"content": [{"type": "text", "text": dump(out)}], "isError": "error" in out and len(out) <= 3})
        except Exception as e:   # a tool that trips over odd data answers with the error, not a 500
            return ok({"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True})
    if method in ("resources/list", "prompts/list"):
        return ok({method.split("/")[0]: []})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
