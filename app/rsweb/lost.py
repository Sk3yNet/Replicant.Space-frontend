"""Lost equipment: devices out of sight, with their last known location, until they're seen again (Devices › Lost).

A device is lost while any of these holds, checked on every device sync:
  surging       on an interstellar trip (the game often leaves a surging device out of the device list until it
                arrives) — or riding in a carrier that is
  unlisted      the game's device list leaves it out (the app keeps such devices 12 h; this record keeps them until seen)
  out of range  no relay of yours reaches it and no replicant is in its system (`in_control_range: false`, or worked
                out from your relaying relays — 7.5 ly — hubs — 15 ly — and where your replicants are)
It's found again once it's listed, in range and not mid-surge; the last 50 finds are kept. One the game says is gone
(decommissioned, destroyed, given away) is dropped. kv "lost": {lost: {code: record}, found: [record + found_at, found_at_location]}.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

KV = "lost"
FOUND_KEEP = 50
RANGE = {"ftl_relay": 7.5, "deep_space_relay_station": 10.0, "system_hub": 15.0}
MOVING = ("surg", "travel", "cruis")


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(s: dict | None) -> dict:
    s = dict(s or {})
    s.setdefault("lost", {})
    s.setdefault("found", [])
    s.setdefault("gone", [])   # explained disappearances: [{code, type, last_location, reason, at}]
    return s


GONE_KEEP = 100
DEAL_REASON = {"trade.completed": "paid in a trade", "contract.completed": "paid to a contract",
               "event.completed": "paid to a location event", "print.completed": "consumed by a print",
               "print.started": "used in a print",   # v3.5.2: component_device_codes, known when the print starts
               "megastructure.contributed": "contributed to a megastructure", "trade.created": "held in a trade's escrow"}


def _window(since: str, hours: int = 48) -> str:
    """The kept window for a shared db.recent_rows memo: never shorter than `hours`, so a caller asking for one day
    doesn't trim the rows another caller needs for two."""
    floor = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    return min(since, floor)


async def returned_by_cancel(db, since: str) -> dict[str, str]:
    """v3.5.2: a canceled print hands its components back (print.cancelled returned_device_codes): {code: when}."""
    import json as _json
    out: dict[str, str] = {}
    # kept in memory and topped up (db.recent_rows): each device sync read these through the arrival index again
    rows = await db.recent_rows("print-cancelled", "event='print.cancelled'", (), _window(since))
    for r in [r for r in rows if (r.get("received_at") or "") >= since and _after_or_at(r.get("created_at"), since)]:
        try:
            p = _json.loads(r["payload"] or "{}") or {}
        except ValueError:
            continue
        for c in p.get("returned_device_codes") or []:
            if isinstance(c, str) and str(r["created_at"] or "") > out.get(c, ""):
                out[c] = str(r["created_at"] or "")
    return out


async def gone_rows(db, codes) -> list[dict]:
    """The newest gone-for-good event (ingest.GONE_EVENTS, or a device.changed_owner that sent it away) of each of
    `codes`, newest first: through event_latest and primary-key reads, never a walk over every event of each device
    (read on every device sync with a device missing)."""
    from .ingest import GONE_EVENTS
    codes = [c for c in dict.fromkeys(codes) if c]
    kinds = (*GONE_EVENTS, "device.changed_owner")
    rows: list[dict] = []
    for i in range(0, len(codes), 500):
        part = codes[i:i + 500]
        rows += await db.fetchall(
            f"SELECT l.dkey AS device_code, e.seq, e.event, e.location, e.payload FROM event_latest l JOIN events e "
            f"ON e.seq = l.seq WHERE l.dkey IN ({','.join('?' * len(part))}) AND l.event IN ({','.join('?' * len(kinds))})",
            (*part, *kinds))
    out = [r for r in rows if r["event"] != "device.changed_owner" or '"received"' not in (r["payload"] or "")]
    return sorted(out, key=lambda r: -r["seq"])


async def reasons(db, codes: list[str]) -> dict[str, str]:
    """Why each of these devices left the list, from the events: {code: reason} for those with an explanation."""
    import json as _json
    codes = [c for c in codes if c]
    if not codes:
        return {}
    out: dict[str, str] = {}
    for r in await gone_rows(db, codes):
        if r["device_code"] in out:
            continue
        try:
            p = _json.loads(r["payload"] or "{}") or {}
        except ValueError:
            p = {}
        loc = r["location"] or ""
        out[r["device_code"]] = {
            "device.destroyed": "destroyed" + (f" at {loc} (asteroid impact)" if "-OBJ-" in loc else (f" at {loc}" if loc else "")),
            "device.lost": "lost in space: flung off by an asteroid diversion" + (f" at {loc}" if loc else ""),
            "device.decommissioned": "decommissioned" + (f" at {loc}" if loc else ""),
            "hub.destroyed": "hub destroyed" + (f" at {loc}" if loc else ""),
            "device.changed_owner": f"sent to replicant {p.get('to_replicant') or '?'}",
        }.get(r["event"], "transferred to another replicant")
    left = [c for c in codes if c not in out]
    if left:
        since = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat(timespec="seconds")
        back = await returned_by_cancel(db, since)
        # two days of deal events, kept in memory and topped up with the rows stored since (db.recent_rows): read in
        # full on every device sync with a device missing, this scan took 529 s live on 2026-12-23 and held the sync
        rows = await db.recent_rows("gone-reasons", f"event IN ({','.join('?' * len(DEAL_REASON))})", tuple(DEAL_REASON), since)
        for r in sorted([r for r in rows if _after_or_at(r.get("created_at"), since)], key=lambda r: r["seq"], reverse=True):
            text = r["payload"] or ""
            for c in [c for c in left if c not in out and c in text
                      and not (r["event"] == "print.started" and back.get(c, "") >= str(r["created_at"] or ""))]:
                out[c] = DEAL_REASON[r["event"]]
    return out


def record_gone(s: dict, recs: list[dict], now: str | None = None) -> None:
    """Add explained disappearances to the record (newest last, the last GONE_KEEP)."""
    have = {g["code"] for g in s["gone"]}
    for r in recs:
        if r["code"] not in have:
            s["gone"].append({**r, "at": now or _now()})
    s["gone"] = s["gone"][-GONE_KEEP:]


def _xyz(p: Any) -> list[float] | None:
    return [float(p.get(k) or 0) for k in "xyz"] if isinstance(p, dict) else None


def covered_stars(devices: list[dict], replicants: dict, pos: dict[str, Any]) -> tuple[set[str], set[str]]:
    """(stars in control range, stars whose position is known). In range: within reach of a relaying relay or an active
    hub of yours, or where one of your replicants is."""
    sources = []
    for d in devices:
        r = RANGE.get(d.get("device_type") or "")
        st = str(d.get("status") or "")
        if r and d.get("location") and not d.get("location_stale") and not st.startswith(("stowed", "compact", "inactive", "idle")):
            p = _xyz(pos.get(star_of(d["location"])))
            if p:
                sources.append((p, r))
    out = {star_of(r.get("location") or r.get("current_location")) for r in (replicants or {}).values()}
    from .relaynet import _near, star_grid
    xyz_all, cells = star_grid(pos)   # each source looks only at the grid cells in its reach (was every star × every source)
    for p, rng in {(tuple(p), rng) for p, rng in sources}:
        out.update(_near(cells, p, rng))
    return {x for x in out if x}, set(xyz_all)


def why_lost(d: dict, by: dict[str, dict], covered: set[str], known: set[str]) -> str | None:
    st = str(d.get("status") or "")
    host = by.get(d.get("stowed_in_device_code") or d.get("attached_to_device_code") or "")
    tr = d.get("travel") or {}
    dest = star_of(tr.get("final_destination") or tr.get("destination"))
    here = star_of(d.get("location"))
    if st.startswith(MOVING) and dest and here and dest != here:
        return "surging"
    if host and host is not d:
        hw = why_lost(host, by, covered, known)
        if hw:
            return f"aboard {host.get('device_code')} ({hw})"
    if d.get("unlisted"):
        return "unlisted"
    if d.get("in_control_range") is False:
        return "out of range"
    if here and here in known and here not in covered:
        return "out of range"
    return None


def update(s: dict, devices: list[dict], replicants: dict, pos: dict[str, Any], gone: set[str] | None = None,
           now: str | None = None) -> dict:
    """Fold one device list into the record. Returns {"lost": [new codes], "found": [codes]}."""
    now = now or _now()
    gone = gone or set()
    by = {d.get("device_code"): d for d in devices}
    covered, known = covered_stars(devices, replicants, pos)
    newly, back = [], []
    for code in [c for c in s["lost"] if c in gone]:
        rec = s["lost"].pop(code)
        s["found"].append({**rec, "found_at": now, "found_location": None,
                           "outcome": rec.get("gone_reason") or ("given away in a deal" if rec.get("given_away") else "gone")})
    for d in devices:
        code = d.get("device_code")
        if not code:
            continue
        why = why_lost(d, by, covered, known)
        rec = s["lost"].get(code)
        fresh_loc = d.get("location") if d.get("location") and not d.get("location_stale") else None
        if why and d.get("device_type") == "vector_charge" and str(d.get("status") or "") == "launched":
            # a detonated charge (it launched a Kuiper object, live 2026-11-16) is used up, not lost
            if rec:
                s["lost"].pop(code)
            record_gone(s, [{"code": code, "type": d.get("device_type"), "last_location": d.get("location"),
                             "reason": "detonated: launched an asteroid"}], now)
            continue
        if why:
            host = d.get("stowed_in_device_code") or d.get("attached_to_device_code")
            tr = d.get("travel") or {}
            if not rec:
                rec = s["lost"][code] = {"code": code, "type": d.get("device_type"), "replicant": d.get("replicant_code"),
                                         "since": now, "last_location": fresh_loc or d.get("location"),
                                         "last_seen": d.get("updated_at") or now}
                newly.append(code)
            elif fresh_loc and not d.get("unlisted") and d.get("in_control_range") is not False:
                rec["last_location"] = fresh_loc   # still visible (e.g. mid-cruise before the surge): keep it current
            if not rec.get("last_location") and host and (by.get(host) or {}).get("location"):
                rec["last_location"] = by[host]["location"]
            rec.update({"reason": why, "status": d.get("status"), "carrier": host,
                        "heading_to": tr.get("final_destination") or tr.get("destination") or rec.get("heading_to"),
                        "arrives_at": tr.get("final_arrives_at") or tr.get("arrives_at") or rec.get("arrives_at"),
                        "updated_at": now})
        elif rec:
            s["lost"].pop(code)
            s["found"].append({**rec, "found_at": now, "found_location": d.get("location"), "outcome": "found"})
            back.append(code)
    s["found"] = s["found"][-FOUND_KEEP:]
    return {"lost": newly, "found": back}


# + devices used up otherwise (docs catalogue): print.completed consumed_device_codes, megastructure.contributed
# contributed_devices, trade.created escrowed.devices — matched by their codes in the payload
DEAL_EVENTS = ("trade.completed", "event.completed", "contract.completed", "print.completed", "megastructure.contributed",
               "trade.created", "print.started")   # print.started: component_device_codes (v3.5.2)


def _after_or_at(created: Any, since: str) -> bool:
    """julianday(created_at) >= julianday(since), as the SQL read had it (game times come with or without an offset)."""
    try:
        t = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return t >= datetime.fromisoformat(since)
    except (TypeError, ValueError):
        return False


async def given_away(db, missing: dict[str, tuple[str | None, str | None]], hours: float = 24) -> set[str]:
    """Devices that left your list because a trade or contract took them as payment. `missing`: {code: (last location,
    device type)}. A deal that completed in the last day counts when its payload names the device, or when it paid
    devices of that type (trade.completed criteria_paid, event.completed consumed) where the device last was — one
    device per unit paid, so a ship that merely left the same spot isn't taken for payment."""
    if not missing:
        return set()
    import json as _json
    from datetime import timedelta
    from .fleets import device_counts
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    # the last day's deal events, kept in memory and topped up with only the rows stored since the last call (1.619.0):
    # each device sync read a whole day of events again (133 s live on 2026-12-21 beside another long read), and before
    # 1.616.0 every deal ever kept through the event index (20+ min).
    window = (datetime.now(timezone.utc) - timedelta(hours=max(hours, 24))).isoformat(timespec="seconds")
    rows = [r for r in await db.recent_rows("deals", f"event IN ({','.join('?' * len(DEAL_EVENTS))})", DEAL_EVENTS, window)
            if (r.get("received_at") or "") >= since and _after_or_at(r.get("created_at"), since)]
    back = await returned_by_cancel(db, since)   # a canceled print's components came back: not used up
    out: set[str] = set()
    for r in rows:
        text = r["payload"] or ""
        try:
            p = _json.loads(text) or {}
        except ValueError:
            p = {}
        out |= {c for c in missing if c in text
                and not (r["event"] == "print.started" and back.get(c, "") >= str(r["created_at"] or ""))}
        paid = p.get("criteria_paid") or p.get("consumed") or {}
        try:
            counts = dict(device_counts(paid.get("devices") if isinstance(paid, dict) else None))
        except (TypeError, ValueError):
            counts = {}
        loc = r["location"] or p.get("location")
        if not counts or not loc:
            continue
        for code, (last, dtype) in sorted(missing.items()):
            if code in out or not last or not counts.get(dtype):
                continue
            if last == loc or ("-" not in loc and star_of(last) == loc):
                out.add(code)
                counts[dtype] -= 1
    return out


async def track(db, devices: list[dict]) -> dict:
    """The device sync's hook: update the record from the list it just stored."""
    s = normalize(await db.kv_get(KV, {}))
    reps = await db.kv_get("replicants", {}) or {}
    from .relaynet import star_pos
    pos = await star_pos(db)
    listed = {d.get("device_code") for d in devices}
    candidates = [c for c in s["lost"] if c not in listed]
    gone: set[str] = set()
    if candidates:
        gone = {r["device_code"] for r in await gone_rows(db, candidates)}
        # paid away in a trade or contract: not lost, just no longer yours
        traded = await given_away(db, {c: (s["lost"][c].get("last_location"), s["lost"][c].get("type")) for c in candidates
                                       if c not in gone})
        for c in traded:
            s["lost"][c]["given_away"] = True
        gone |= traded
        why = await reasons(db, sorted(gone))
        for c in gone:
            if c in s["lost"] and why.get(c):
                s["lost"][c]["gone_reason"] = why[c]
    out = update(s, devices, reps, pos, gone)
    await db.kv_set(KV, s)
    return out
