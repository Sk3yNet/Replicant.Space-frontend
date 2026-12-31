"""Turn raw game events into human text, notifications and the since-last-visit digest."""
from __future__ import annotations

import asyncio
import logging
import time
import re

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import DB, now_iso, row_event
from .shapes import as_amounts, game_time

log = logging.getLogger("rsweb.notify")

# Event feed level: alert = needs attention, done = something was accomplished, info = everything else.
ALERT_EVENTS = {
    "hub.warning", "hub.destroyed", "system.object_detected", "system.devices_halted",
    "system.impact_warning", "system.object_impacted", "device.destroyed", "device.lost",
    "teleport.failed", "triangulation.failed", "directive.paused", "simulation.expired",
    "terraform.device_deactivated", "terraform.deactivated",   # v3.2.0: capacity under 20 % switches them off
}
# Notification level: error (needs you — the only kind the bell's badge counts), warning, info (incl. accomplishments).
# An asteroid that has hit is past acting on (owner 2026-10-24): a warning, not an error. The impact warning stays an error.
IMPACTED_EVENTS = {"system.object_impacted"}
# A newly detected asteroid is a day or more out and Asteroid defense takes it from there (propulsors, rescues): a warning
# (Joe 2026-11-15, errors only when you must act); the hour-ahead impact warning stays an error.
WARNING_EVENTS = {"hub.warning", "system.object_detected"}
ERROR_EVENTS = ALERT_EVENTS - WARNING_EVENTS - IMPACTED_EVENTS
# Expected and frequent (a belt's sites close, salvage runs out): the feed and the digest have them, no notification.
# An impact is past acting on and, with rock chasers launching rocks, comes every few minutes (2026-11-20 review: most of
# 1,700 unread notifications); lost devices still raise device.destroyed. The feed and Defence page keep them.
QUIET = {"site.depleted", "salvage.depleted"} | IMPACTED_EVENTS
DONE_EVENTS = {
    "print.completed", "travel.arrived", "scan.completed", "search.completed", "directive.completed",
    "event.completed", "trade.completed", "prospect.completed", "teleport.completed",
    "story.awakened", "megastructure.contributed", "relay.activated", "hub.activated",
    "system.object_diverted", "system.object_off_target", "salvage.discovered", "event.discovered", "triangulation.complete",
    "simulation.completed", "device.decommissioned", "ward.activated", "blueprint.unlocked", "device.discovered",
}
# Done-events that also raise a notification (the rest just go in the digest/feed).
# Routine results the automations produce all day (prints, directives, prospects, relay/hub switch-ons, salvage finds,
# hub upkeep) stay in the feed only (Joe 2026-11-12: cut unnecessary notifications).
NOTIFY_DONE = {
    "event.completed", "trade.completed", "teleport.completed", "story.awakened", "event.discovered",
    "triangulation.complete", "simulation.completed", "system.object_off_target", "device.discovered",
}
# Info-level events that still raise a notification.
NOTIFY_INFO = {"multiplayer.replicant_entered", "trade.created", "trade.deleted", "device.commented"}
NOISY = {"ami.mining.digest", "ami.survey.digest", "ami.transport.digest", "bobnet.new", "experience.gained"}


def star_of_loc(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def level_of(event: str) -> str:
    if event in ALERT_EVENTS:
        return "alert"
    if event in DONE_EVENTS:
        return "done"
    return "info"


def _res(d: Any) -> str:
    amounts = as_amounts(d)
    return ", ".join(f"{v:g} {k}" for k, v in amounts.items())


def _when(v: Any) -> str:
    """A game time for a notice, in the app's time zone (TZ), e.g. "Dec 3, 2:33 PM EST"; as given when unreadable."""
    dt = game_time(v)
    if dt is None:
        return str(v or "?")
    try:
        import os
        from zoneinfo import ZoneInfo
        dt = dt.astimezone(ZoneInfo(os.getenv("TZ") or "America/New_York"))
    except Exception:
        dt = dt.astimezone(timezone.utc)
    return f"{dt:%b} {dt.day}, {dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'} {dt.tzname()}"


def describe(ev: dict) -> str:
    """One-line human description of an event."""
    e = ev.get("event", "")
    p = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    dev = ev.get("device_type") or "device"
    dc = ev.get("device_code") or ""
    who = f"{dev.replace('_', ' ')} {dc}".strip()
    loc = ev.get("location") or p.get("location") or ""
    match e:
        case "travel.departed":
            return f"{who} departed {p.get('origin', '?')} → {p.get('destination', '?')} ({p.get('travel_type', '')})"
        case "travel.arrived":
            return f"{who} arrived at {p.get('destination', loc)}"
        case "travel.cancelled":
            return f"{who} canceled travel to {p.get('destination', '?')}"
        case "print.started":
            return f"Printing {p.get('device_type', '?')} at {loc}"
        case "print.cancelled":
            back = p.get("returned_device_codes") or []
            return f"Print of {p.get('device_type', '?')} canceled at {loc}" + (f" ({len(back)} device(s) handed back)" if back else "")
        case "print.completed":
            return f"Printed {p.get('device_type', '?')} {p.get('new_device_code', '')} at {loc}"
        case "mining.started":
            return f"{who} mining {p.get('resource_type', '?')} at {p.get('site') or loc}"
        case "mining.stopped":
            return f"{who} stopped mining {p.get('resource_type', '?')} ({p.get('quantity_mined', 0)} mined)"
        case "mining.retargeted":
            return f"{who} switched {p.get('old_resource')} → {p.get('new_resource')}"
        case "scan.started" | "search.started":
            return f"{who} started {p.get('scan_type') or p.get('search_type') or 'scan'} of {p.get('scan_target') or p.get('search_target') or loc}"
        case "scan.completed" | "search.completed":
            return f"{who} finished {p.get('scan_type') or p.get('search_type') or 'scan'} of {p.get('scan_target') or p.get('search_target') or loc}"
        case "transport.collected":
            return f"{who} collected {_res(p.get('resources'))}"
        case "transport.delivered":
            return f"{who} delivered {_res(p.get('resources'))}"
        case "experience.gained":
            return f"+{p.get('amount', 0)} XP ({p.get('source', '')})"
        case "message.new":
            return f"Message: {p.get('title', '')}"
        case "bobnet.new":
            return f"[{p.get('channel', '')}] {p.get('replicant_name', '?')}: {p.get('message', '')}"
        case "hub.warning":
            return f"Hub warning at {loc}: {p.get('warning_type', '')} (capacity {p.get('capacity', '?')})"
        case "system.impact_warning":
            # named by the struck body: the envelope location is often in another system altogether (live 2026-12-03:
            # FALQUORYX-1-L4 for a strike on KELMONENT-1, and the one warned device was at KELMONENT)
            codes = p.get("device_codes") or []
            dest = p.get("destination") or loc or "?"
            n = len(codes)
            at_risk = (f" — your device {codes[0]} is at risk" if n == 1
                       else f" — {n} of your devices are at risk" if n else "")
            return f"Impact warning: an object hits {dest} at {_when(p.get('impact_eta'))}{at_risk}; anything left is destroyed"
        case "system.object_impacted":   # v3.6.0 adds description, composition, approach_speed/angle, depleted
            fx = p.get("terraform_effects")
            what = p.get("description") or (f"{p.get('composition')} impact" if p.get("composition") else "")
            return (f"Object {p.get('object_designation') or loc} impacted {p.get('impact_target', '?')}" + (f": {what}" if what else "")
                    + (" (mined out: no terraform effect)" if p.get("depleted") else f" ({fx})" if fx else ""))
        case "system.object_off_target":   # v3.6.0: will miss; minable until flung out of the system at the ETA
            return (f"Object {p.get('object_designation') or loc} is off target: it will miss {p.get('impact_target', '?')} "
                    "and be flung out of the system (anything left there is lost)")
        case "system.object_diverted":
            return (f"Object {loc} diverted from {p.get('impact_target', '?')}" if p.get("outcome") != "partial"
                    else f"Object {loc} only partly diverted: the game counts it as an impact on {p.get('impact_target', '?')}")
        case "device.destroyed":
            return f"{who} was destroyed" + (f" at {loc}" if loc else "")
        case "device.lost":
            return f"{who} was lost in space" + (f" from {loc}" if loc else "") + " (flung off by a diversion)"
        case "system.object_detected":
            return f"Object {p.get('object_designation')} detected, impact target {p.get('impact_target')} ETA {_when(p.get('impact_eta'))}"
        case "directive.set":
            return f"{who} directive set: {p.get('directive')}"
        case "directive.completed":
            return f"{who} completed directive {p.get('directive')}"
        case "directive.paused":
            return f"{who} paused directive {p.get('directive')}"
        case "device.commented":   # someone commented on your information beacon (v4.1.0)
            from .infobeacons import commented_line
            return commented_line({"device_code": dc, "location": loc, **p})
        case "trade.completed":
            return f"Trade {p.get('trade_name') or p.get('trade_code')} completed ({p.get('role', '')})"
        case "prospect.completed":
            return f"Observatory found {p.get('stars_generated', 0)} new stars"
        case "teleport.completed":
            return f"Teleported to {p.get('destination_star')}"
        case "teleport.failed":
            return f"Teleport failed: {p.get('reason')}"
        case "story.awakened":
            return f"New replicant awakened: {p.get('new_replicant_name')}"
        case "device.decommissioned":
            return f"{who} decommissioned, recovered {_res(p.get('resources_recovered'))}"
        case "blueprint.unlocked":   # v3.6.1: source is xp, achievement or decommission
            src = {"xp": "experience", "decommission": "decommissioning"}.get(p.get("source"), p.get("source"))
            return f"Blueprint unlocked: {str(p.get('device_type') or '?').replace('_', ' ')}" + (f" (by {src})" if src else "")
        case "device.discovered":   # v3.6.2: a scan in some story activities finds a device (e.g. a guidance chip)
            t = str(p.get("device_type") or "device").replace("_", " ")
            return f"Scan discovered a {t} {p.get('device_code') or ''}".rstrip() + (f" at {loc}" if loc else "")
        case "salvage.discovered":
            return f"Salvage found: {p.get('name') or p.get('designation')} at {p.get('location', loc)}"
        case "event.discovered":
            return f"Event discovered: {p.get('title') or p.get('designation')}"
        case "event.completed":
            return f"Event completed: {p.get('designation')}"
        case "multiplayer.replicant_entered":
            return f"Replicant {p.get('replicant_name') or p.get('replicant_code')} entered {ev.get('star') or star_of_loc(loc) or 'your system'}"
        case "multiplayer.replicant_left":
            return f"Replicant {p.get('replicant_name') or p.get('replicant_code')} left {ev.get('star') or star_of_loc(loc) or 'your system'}"
        case "trade.created":
            return f"Trade {p.get('name') or p.get('trade_code')} listed (stock {p.get('stock')})"
        case "trade.deleted":
            return f"Trade {p.get('name') or p.get('trade_code')} removed ({p.get('remaining_stock')} left, escrow released)"
        case "diversion.activated":   # diversion.* left the game in v4.0.0: kept for older log entries
            return f"{who} started diverting {p.get('object_designation')}"
        case "diversion.diverted":
            return f"Asteroid {p.get('object_designation')} diverted ({p.get('outcome')})"
        case "diversion.impacted":
            return f"Asteroid {p.get('object_designation')} impacted"
        case "hub.maintained":
            return f"Hub maintained, capacity {p.get('capacity')}"
        case "site.depleted" | "salvage.depleted":
            return f"Site depleted: {p.get('site')}"
        case _ if e.startswith("ami.") and e.endswith(".digest"):
            act = p.get("activity") if isinstance(p.get("activity"), dict) else {}
            return f"{who} digest ({p.get('directive', '')}): {act.get('event_count', 0)} events"
    extra = f" at {loc}" if loc else ""
    return f"{e} — {who}{extra}"


EVENT_ECHO = re.compile(r"\s*event (completed|discovered|expired|failed|cancelled)\b", re.I)


def notification_for(ev: dict) -> dict | None:
    e = ev.get("event", "")
    if e in QUIET:
        return None
    if e == "message.new" and EVENT_ECHO.match(str((ev.get("payload") or {}).get("title") or "")):
        return None   # the game's message repeating a contract's event, which has its own notice (Joe 2026-12-03)
    if e in ERROR_EVENTS:
        level = "error"
    elif e in WARNING_EVENTS:
        level = "warning"
    elif e in NOTIFY_DONE:
        level = "done"
    elif e == "message.new" or e in NOTIFY_INFO:
        level = "info"
    else:
        return None
    link = f"/devices/{ev['device_code']}" if ev.get("device_code") else "/events"
    if e == "message.new":
        link = "/messages"
    elif e.startswith("multiplayer."):
        link = "/traffic"
    elif e.startswith(("diversion.", "system.object_", "system.impact_warning")):
        link = "/defence"
    elif e.startswith("trade."):
        link = "/shop"
    elif e == "device.commented":
        link = f"/devices/{ev['device_code']}" if ev.get("device_code") else "/info-beacons"
    return {"level": level, "title": describe(ev), "link": link}


def kind(level: str | None) -> str:
    """error / warning / info for the notification toggles ('done' is info; 'alert' is from before 1.37 and 'mention'
    a BobNet mention: warnings)."""
    return {"error": "error", "warning": "warning", "alert": "warning", "mention": "warning"}.get(str(level or ""), "info")


BADGE_LEVELS = ("error", "mention")   # what the bell's badge counts


async def unread_errors(db: DB) -> int:
    """What the bell's badge shows: unread errors and mentions."""
    row = await db.fetchone("SELECT COUNT(*) AS n FROM notifications WHERE read=0 AND level IN ('error','mention')")
    return row["n"] if row else 0


# --- mentions: messages that name one of your replicants ----------------------------------------
async def my_names(db: DB) -> list[str]:
    """Your replicants' names, and their base name without a "-N" suffix (Sk3y-1, Sk3y-4 → also Sk3y), so a message
    naming any of them, or just Sk3y, counts as mentioning you."""
    import re
    reps = await db.kv_get("replicants", {}) or {}
    names = {str(r.get("name")).strip() for r in reps.values() if isinstance(r, dict) and r.get("name")}
    names |= {re.sub(r"-\d+$", "", n) for n in names}
    return sorted(n for n in names if len(n) >= 2)


def name_parts(names: list[str]) -> list[str]:
    """The names, and each part of a name with underscores (Hester_Towline → also Hester and Towline; parts of 3
    letters or more, Joe 2026-10-29). Hyphens split too, so a clan tag (SK3Y-Regina_Solforge, 1.322.0) leaves Regina
    and Solforge, and the name without the tag, matching."""
    import re
    out = list(names)
    for n in names:
        n = str(n)
        if "-" in n:
            bare = n.split("-", 1)[1]
            if bare and bare not in out:
                out.append(bare)
        out += [x for x in re.split(r"[_-]", n) if len(x) >= 3 and x not in out]
    return out


def mentions(text: Any, names: list[str]) -> bool:
    """`text` names one of `names`, or a part of one between underscores, as a whole word, any case ("@Sk3y", "sk3y?",
    "Sk3y-4", "towline" for Hester_Towline yes; "Sk3yNet" no). "_" counts as a word character, so "Hester_Towline"
    itself still matches whole."""
    import re
    t = str(text or "")
    return any(re.search(rf"(?<![^\W_]){re.escape(n)}(?![^\W_])", t, re.IGNORECASE) for n in name_parts(names))


def is_mine(ev: dict, names: list[str], codes: set[str]) -> bool:
    p = ev.get("payload") or {}
    return p.get("replicant_code") in codes or str(p.get("replicant_name") or "").lower() in {n.lower() for n in names}


async def add_mention(db: DB, ev: dict) -> dict | None:
    """A BobNet message mentioning you (not your own): a 'mention' notification, which the bell's badge counts."""
    if ev.get("event") != "bobnet.new":
        return None
    names = await my_names(db)
    codes = set((await db.kv_get("replicants", {}) or {}).keys())
    p = ev.get("payload") or {}
    if not names or is_mine(ev, names, codes) or not mentions(p.get("message"), names):
        return None
    n = {"level": "mention", "title": f"Mentioned on BobNet — {describe(ev)}", "link": "/messages"}
    cur = await db.execute("INSERT INTO notifications(event_id, level, title, body, link, created_at) VALUES(?,?,?,?,?,?)",
                           (str(ev.get("id")), n["level"], n["title"], None, n["link"], now_iso()))
    n["id"] = cur.lastrowid
    return n


# A terraform device switched off: an error when the game did it (capacity under 20 %), nothing when we asked for it.
SWITCHED_OFF = {"terraform.device_deactivated", "terraform.deactivated"}
OWN_COMMAND_MINUTES = 20


SENT_OFF: dict[str, float] = {}   # device code -> when a deactivate went out (monotonic), noted before it is sent


def note_command(path: str, body) -> None:
    """Remember a deactivate as it goes out: the game's terraform.device_deactivated can arrive before the actions row
    is written (live 2026-11-20: BA8DF4F3, switched off on the console at 03:56:22, still raised a 'needs you' error)."""
    if isinstance(body, dict) and body.get("command") == "deactivate" and str(path).startswith("/devices/"):
        import time
        now = time.monotonic()
        for k in [k for k, t in SENT_OFF.items() if now - t > OWN_COMMAND_MINUTES * 60]:
            SENT_OFF.pop(k, None)
        SENT_OFF[str(path).rstrip("/").split("/")[2]] = now


async def commanded_off(db: DB, code: str | None) -> bool:
    """Did you (a console, a device page) or an automation send this device a deactivate lately? Its
    terraform.device_deactivated is then the answer to that, not news (2026-11-16: ~45 'needs you' errors in a night were
    Joe's own switch-offs on the Terraforming console)."""
    if not code:
        return False
    import time
    if code in SENT_OFF and time.monotonic() - SENT_OFF[code] <= OWN_COMMAND_MINUTES * 60:
        return True
    since = (datetime.now(timezone.utc) - timedelta(minutes=OWN_COMMAND_MINUTES)).isoformat(timespec="seconds")
    row = await db.fetchone("SELECT 1 FROM actions WHERE path=? AND at>=? AND body LIKE ? AND (status IS NULL OR status<400) "
                            "LIMIT 1", (f"/devices/{code}", since, '%"deactivate"%'))
    return bool(row)


OWN_LAUNCH_MATCH_MIN = 90   # a launch's saved ETA drifts from the game's (OBJ-134: 19:42 at launch, warned for 20:17)


async def own_launch(db: DB, p: dict, location: str | None = None) -> str | None:
    """The rock you launched that a system.impact_warning is about, or None. The warning names no rock, only the body and
    the ETA: the tracked rock it matches (defence.warning_object) if that one is yours, else a launch (kv launched_rocks)
    at the same body due within OWN_LAUNCH_MATCH_MIN."""
    from . import defence as dfn
    mine = await db.kv_get("launched_rocks", {}) or {}
    objs = await db.kv_get("objects", {}) or {}
    des = dfn.warning_object(p, location, objs)
    if des:
        return des if (des in mine or (objs.get(des) or {}).get("launched_by_you")) else None
    dest, eta = str(p.get("destination") or "").upper(), dfn._ts(p.get("impact_eta"))
    if not dest or not eta:
        return None
    for k, r in mine.items():
        t = dfn._ts(r.get("impact_eta")) if isinstance(r, dict) else None
        if t and str(r.get("destination") or "").upper() == dest and abs((t - eta).total_seconds()) <= OWN_LAUNCH_MATCH_MIN * 60:
            return k
    return None


async def add_notification(db: DB, ev: dict) -> dict | None:
    n = notification_for(ev)
    if not n:
        return None
    if ev.get("event") in SWITCHED_OFF and await commanded_off(db, ev.get("device_code")):
        return None
    if ev.get("event") == "system.impact_warning" and n["level"] == "error":
        own = await own_launch(db, ev.get("payload") or {}, ev.get("location"))
        if own:   # Joe 2026-12-29: a rock you launched (a chaser's, a Terraforming drop) hits as planned; evacuation
            # still clears the spot, nothing needs you (KELMONENT-OBJ-134 vs F9313647 on 12-28 was an error)
            n["level"] = "warning"
            n["title"] += f" (your own launch, {own})"
    cur = await db.execute(
        "INSERT INTO notifications(event_id, level, title, body, link, created_at) VALUES(?,?,?,?,?,?)",
        (str(ev.get("id")), n["level"], n["title"], None, n["link"], now_iso()),
    )
    n["id"] = cur.lastrowid
    return n


# --- visits ------------------------------------------------------------------

def _parse(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def touch_visit(db: DB, email: str, gap_minutes: int) -> dict:
    """Record a page view; start a new visit after a long enough gap.

    baseline_at = when the previous visit ended, i.e. the "since" of the digest.
    """
    now = datetime.now(timezone.utc)
    row = await db.fetchone("SELECT * FROM visitors WHERE email=?", (email,))
    if not row:
        baseline = (now - timedelta(hours=24)).isoformat(timespec="seconds")
        row = {"email": email, "last_seen_at": now.isoformat(timespec="seconds"),
               "visit_started_at": now.isoformat(timespec="seconds"), "baseline_at": baseline,
               "digest_dismissed": 0}
        await _save_visit(db, row, new=True)
        row["new_visit"] = True
        return row
    last = _parse(row["last_seen_at"])
    new_visit = now - last > timedelta(minutes=gap_minutes)
    if new_visit:
        row["baseline_at"] = row["last_seen_at"]
        row["visit_started_at"] = now.isoformat(timespec="seconds")
        row["digest_dismissed"] = 0
    row["last_seen_at"] = now.isoformat(timespec="seconds")
    await _save_visit(db, row)
    row["new_visit"] = new_visit
    return row


VISIT_FIELDS = ("email", "last_seen_at", "visit_started_at", "baseline_at", "digest_dismissed")


async def save_visit(db: DB, row: dict, new: bool = False) -> None:
    """Write a page view (touch_visit). In the core, or a server that isn't split."""
    if new:
        await db.execute(
            "INSERT INTO visitors(email, last_seen_at, visit_started_at, baseline_at) VALUES(?,?,?,?) "
            "ON CONFLICT(email) DO NOTHING",   # two tabs on a first visit
            (row["email"], row["last_seen_at"], row["visit_started_at"], row["baseline_at"]))
        return
    await db.execute(
        "UPDATE visitors SET last_seen_at=?, visit_started_at=?, baseline_at=?, digest_dismissed=? WHERE email=?",
        (row["last_seen_at"], row["visit_started_at"], row["baseline_at"], row["digest_dismissed"] or 0, row["email"]))


async def _save_visit(db: DB, row: dict, new: bool = False) -> None:
    """The page process of a split server never writes: a write there made the whole page be drawn a second time in
    the core (every full page load since 2.3.0, at the core's pace: 80 s pages and a 504 on 2026-12-31). It hands the
    page view to the core instead, without waiting for it."""
    if getattr(db, "role", "") != "web":
        await save_visit(db, row, new)
        return
    from . import corefwd
    from .db import detached_task
    body = {**{k: row.get(k) for k in VISIT_FIELDS}, "new": new}

    async def send() -> None:
        try:
            await corefwd.client().post("/_core/visit", json=body, timeout=30.0)
        except Exception as e:  # noqa: BLE001  (a lost page view only moves the digest's "since")
            log.info("page view not saved in the core: %s", e)
    t = detached_task(send(), "visit")
    _sending.add(t)
    t.add_done_callback(_sending.discard)


_sending: set = set()   # page views on their way to the core (a task nobody holds can be collected before it runs)


# --- digest --------------------------------------------------------------------

DIGEST_SECONDS = 300
_digests: dict = {}   # {(db path, since): (monotonic time, digest)}: an overnight digest decodes tens of thousands of events


async def build_digest(db: DB, since: str) -> dict:
    """Summarize what happened and what was accomplished since `since` (ISO). Kept DIGEST_SECONDS per `since`, and the
    events are decoded and counted in a thread: after a night away that's tens of thousands of scans and AMI digests, and
    doing it on the event loop at every Dashboard load held the page past its timeout (Joe 2026-11-24)."""
    key = (db.path, since)
    hit = _digests.get(key)
    if hit and time.monotonic() - hit[0] < DIGEST_SECONDS:
        return hit[1]
    # a seq range found through the arrival index: "WHERE received_at > ? ORDER BY seq" let SQLite walk the whole
    # events table in seq order (2+ GB live), 400-700 s per Dashboard load on 2026-12-25, and two of them with a
    # connector search took every read connection while the engine waited behind them (asteroid sync stalled 10 min)
    rows = await db.fetchall(
        "SELECT * FROM events WHERE seq > COALESCE((SELECT seq FROM events WHERE received_at > ? "
        "ORDER BY received_at LIMIT 1) - 1, (SELECT MAX(seq) FROM events)) ORDER BY seq", (since,)
    )
    s = await asyncio.to_thread(_digest_events, rows)
    out = await _digest_finish(db, since, s)
    if len(_digests) > 20:
        _digests.clear()
    _digests[key] = (time.monotonic(), out)
    return out


def _digest_events(rows: list[dict]) -> dict:
    """The event half of build_digest (pure, run in a thread)."""
    events = [row_event(r) for r in rows]
    counts = Counter(e["event"] for e in events)
    printed: Counter = Counter()
    mined: Counter = Counter()
    delivered: Counter = Counter()
    arrivals: list[str] = []
    scans: list[str] = []
    xp = 0
    directives: list[str] = []
    other_done: list[str] = []
    alerts: list[dict] = []
    ami_latest: dict[str, dict] = {}
    for e in events:
        p = e["payload"] if isinstance(e["payload"], dict) else {}
        name = e["event"]
        if name == "print.completed":
            printed[p.get("device_type", "?")] += 1
        elif name == "mining.stopped":
            mined[p.get("resource_type", "?")] += _num(p.get("quantity_mined"))
        elif name == "transport.delivered":
            for k, v in as_amounts(p.get("resources")).items():
                delivered[k] += v
        elif name == "travel.arrived":
            arrivals.append(f"{e.get('device_type') or 'device'} {e.get('device_code') or ''} → {p.get('destination') or e.get('location')}")
        elif name in ("scan.completed", "search.completed"):
            scans.append(describe(e))
        elif name == "experience.gained":
            xp += int(_num(p.get("amount")))
        elif name == "directive.completed":
            directives.append(describe(e))
        elif name.startswith("ami.") and name.endswith(".digest"):
            ami_latest[e.get("device_code") or "?"] = e
        elif name in DONE_EVENTS:
            other_done.append(describe(e))
        if name in ALERT_EVENTS:
            alerts.append({"text": describe(e), "at": e.get("created_at") or e.get("received_at")})
    notable: dict[str, dict] = {}
    for e in events:
        if e["event"] in NOTIFY_DONE:
            t = describe(e)
            n = notable.setdefault(t, {"text": t, "n": 0})
            n["n"] += 1
            n["at"] = e.get("created_at") or e.get("received_at")
    return {"n": len(events), "counts": counts, "printed": printed, "mined": mined, "delivered": delivered,
            "arrivals": arrivals, "scans": scans, "xp": xp, "directives": directives, "other_done": other_done,
            "alerts": alerts, "notable": notable,
            "ami": [{"code": k, "text": describe(v), "payload": v["payload"]} for k, v in ami_latest.items()]}


async def _digest_finish(db: DB, since: str, s: dict) -> dict:
    printed, xp, counts, arrivals, notable = s["printed"], s["xp"], s["counts"], s["arrivals"], s["notable"]
    # The card's short version (Joe 2026-11-16): what needs you (error notifications, the same filter the bell uses: no
    # switch-offs you sent, no warnings the automations handle), repeats folded into one line, and the few results
    # worth knowing; routine arrivals, scans, directives, switch-ons and AMI digests stay on the full /digest page.
    needs: dict[str, dict] = {}
    for r in await db.fetchall("SELECT title, link, created_at FROM notifications WHERE level='error' AND read=0 "
                               "AND created_at > ? ORDER BY id", (since,)):
        n = needs.setdefault(r["title"], {"text": r["title"], "link": r["link"], "n": 0})
        n["n"] += 1
        n["at"] = r["created_at"]
    inv_delta = await inventory_delta(db, since)
    unlocked = [u["device_type"] for u in await db.kv_get("blueprint_unlocks", []) or [] if u.get("at", "") > since]
    headline_bits = []
    if printed:
        headline_bits.append(f"printed {sum(printed.values())} device(s)")
    gained = {k: v for k, v in inv_delta.items() if v > 0}
    if gained:
        headline_bits.append(f"stockpiles +{int(sum(gained.values()))} units")
    if xp:
        headline_bits.append(f"+{xp} XP")
    if unlocked:
        headline_bits.append(f"{len(unlocked)} new blueprint(s)")
    if needs:
        headline_bits.insert(0, f"{len(needs)} thing(s) need you")
    return {
        "needs_you": sorted(needs.values(), key=lambda x: x["at"], reverse=True)[:10],
        "notable": sorted(notable.values(), key=lambda x: x["at"] or "", reverse=True)[:10],
        "since": since,
        "total_events": s["n"],
        "headline": ", ".join(headline_bits) if headline_bits else "quiet, nothing notable happened",
        "printed": dict(printed),
        "mined": {k: int(v) for k, v in s["mined"].items()},
        "delivered": {k: int(v) for k, v in s["delivered"].items()},
        "inventory_delta": {k: int(v) for k, v in inv_delta.items() if v},
        # the card shows the 8 biggest changes (in either direction), the full page all of them
        "stock_top": dict(sorted(((k, int(v)) for k, v in inv_delta.items() if int(v)), key=lambda kv: -abs(kv[1]))[:8]),
        "arrivals": arrivals[-15:],
        "arrivals_total": len(arrivals),
        "scans": s["scans"][-10:],
        "xp": xp,
        "unlocked": unlocked,
        "directives": s["directives"],
        "other_done": s["other_done"][-15:],
        "alerts": s["alerts"][-20:],
        "ami": s["ami"],
        "top_events": counts.most_common(8),
    }


async def inventory_delta(db: DB, since: str) -> dict[str, float]:
    """Total stockpile change per resource between the snapshot at/before `since` and the latest."""
    latest = await db.fetchone("SELECT MAX(ts) AS ts FROM inventory_history")
    if not latest or not latest["ts"]:
        return {}
    base = await db.fetchone("SELECT MAX(ts) AS ts FROM inventory_history WHERE ts <= ?", (since,))
    if not base or not base["ts"]:
        base = await db.fetchone("SELECT MIN(ts) AS ts FROM inventory_history")
    if base["ts"] == latest["ts"]:
        return {}
    a = {r["resource"]: r["qty"] for r in await db.fetchall(
        "SELECT resource, qty FROM inventory_history WHERE ts=?", (base["ts"],))}
    b = {r["resource"]: r["qty"] for r in await db.fetchall(
        "SELECT resource, qty FROM inventory_history WHERE ts=?", (latest["ts"],))}
    out: dict[str, float] = defaultdict(float)
    for k in set(a) | set(b):
        out[k] = b.get(k, 0) - a.get(k, 0)
    return dict(out)


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0
