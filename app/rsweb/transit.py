"""Devices in transit, for the maps: where along their route they are, and which way they're heading.

A moving device's `travel` (live shape, 2026-10-06):
    {"origin": "OTHDANAX-2", "destination": "OTHDANAX-OORT", "final_destination": …, "departed_at": …, "arrives_at": …,
     "final_arrives_at": …, "progress_percent": 83.2, "type": "cruise", "stage": "decelerating",
     "route": [{"leg": 1, "from": "OTHDANAX-2", "to": "OTHDANAX-OORT", "type": "cruise", "time_seconds": 8483.6, …}]}
Legs are cruise (inside a system) or surge / surge_hop (between stars); since the first season 4 patch (2026-11-17) a
wormhole transit (DELTA-OBJ-2 → TWAFFY, no transit time) is a leg of its own. Each leg gets absolute start/end times (spread
over departed_at → final_arrives_at by its share of the route time), so the maps can place the device at any moment.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def star_of(loc: str | None) -> str:
    return (loc or "").split("-")[0]


def _ts(v: Any) -> float | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()   # no offset: UTC, like everywhere else


def is_jump(leg: dict) -> bool:
    """A wormhole transit leg: no transit time, so it takes no share of the trip (the exact type name is unverified
    live: anything naming a wormhole or gate counts)."""
    t = str(leg.get("type") or "").lower()
    return "wormhole" in t or "gate" in t


def trip(d: dict, now: float | None = None) -> dict | None:
    """The device's current trip with timed legs, or None when it isn't traveling (or the trip is long over)."""
    tr = d.get("travel") or {}
    t0 = _ts(tr.get("departed_at"))
    t1 = _ts(tr.get("final_arrives_at") or tr.get("arrives_at"))
    if not tr or t0 is None or t1 is None or t1 <= t0:
        return None
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    if t1 < now - 120:
        return None   # arrived a while ago; the device list just hasn't caught up
    legs = [x for x in tr.get("route") or [] if isinstance(x, dict) and x.get("from") and x.get("to")]
    if not legs:
        legs = [{"from": tr.get("origin"), "to": tr.get("final_destination") or tr.get("destination"),
                 "type": tr.get("type") or "cruise", "time_seconds": t1 - t0}]
    # each leg's share of the trip: its own time, or (without one) the average of the timed legs — all equal when
    # no leg has a time — scaled so the legs fill departure → arrival
    times = [float(x.get("time_seconds") or 0) for x in legs]
    timed = [s for s in times if s > 0]
    guess = sum(timed) / len(timed) if timed else 1.0
    weights = [0.0 if is_jump(x) else s if s > 0 else guess for x, s in zip(legs, times)]
    if not sum(weights):
        weights = [1.0] * len(legs)
    scale, at, out = (t1 - t0) / sum(weights), t0, []
    for x, w in zip(legs, weights):
        dt = w * scale
        out.append({"from": x["from"], "to": x["to"], "type": x.get("type") or "cruise", "t0": at, "t1": at + dt})
        at += dt
    return {"code": d.get("device_code"), "device_type": d.get("device_type"), "status": d.get("status"),
            "origin": tr.get("origin") or legs[0]["from"], "destination": tr.get("final_destination") or tr.get("destination"),
            "t0": t0, "t1": t1, "progress": max(0.0, min(1.0, (now - t0) / (t1 - t0))), "eta": max(0, int(t1 - now)),
            "legs": out}


def trips(devices: list[dict], now: float | None = None) -> list[dict]:
    """Every device's trip, devices traveling together (same route, arriving within a minute) as one."""
    groups: dict[tuple, dict] = {}
    for d in devices:
        t = trip(d, now)
        if not t:
            continue
        key = (t["origin"], t["destination"], tuple((x["from"], x["to"]) for x in t["legs"]), round(t["t1"] / 60))
        g = groups.get(key)
        if g:
            g["codes"].append(t["code"])
            g["types"].append(t["device_type"])
        else:
            groups[key] = {**t, "codes": [t["code"]], "types": [t["device_type"]]}
    out = list(groups.values())
    for g in out:
        g["label"] = describe(g)
    return sorted(out, key=lambda g: (g["t1"], g["codes"][0]))


def describe(g: dict) -> str:
    """'A42C5AB6 survey drone', or '3× survey drone' (or '3 devices' when they differ)."""
    n = len(g["codes"])
    kinds = sorted(set(t or "device" for t in g["types"]))
    if n == 1:
        return f"{g['codes'][0]} {kinds[0].replace('_', ' ')}"
    return f"{n}× {kinds[0].replace('_', ' ')}" if len(kinds) == 1 else f"{n} devices"


def galaxy_movers(groups: list[dict], positions: dict[str, dict]) -> list[dict]:
    """Trips between stars, for the galaxy map: their legs as segments between star positions with times (ms).
    A cruise leg keeps the device at its star; legs to or from a star we have no position for are left out. A wormhole
    leg is marked `gate`, and so is the trip (`via_gate`)."""
    out = []
    for g in groups:
        if star_of(g["origin"]) == star_of(g["destination"]):
            continue
        segs = []
        for x in g["legs"]:
            a, b = positions.get(star_of(x["from"])), positions.get(star_of(x["to"]))
            if not a or not b:
                continue
            sg = {"a": a, "b": b, "t0": int(x["t0"] * 1000), "t1": int(x["t1"] * 1000)}
            if is_jump(x):
                sg["gate"] = True   # a wormhole transit: the map draws it as two apertures, not a line across the galaxy
            segs.append(sg)
        if not segs:
            continue
        out.append({"label": g["label"], "codes": g["codes"], "origin": star_of(g["origin"]),
                    "destination": g["destination"], "t0": int(g["t0"] * 1000), "t1": int(g["t1"] * 1000), "segs": segs,
                    "via_gate": any(sg.get("gate") for sg in segs)})
    return out


def carrier_loads(movers: list[dict], devices: list[dict]) -> None:
    """Adds "load" to each galaxy mover that carries anything (Joe 2026-12-03, map carrier colors): resources aboard
    against its holds ({used, cap, cargo: {resource: n}}) and the devices riding it (stowed in or attached to a member
    that isn't itself in the group). A mover with no hold and no riders gets none."""
    by_code = {d.get("device_code"): d for d in devices}
    riders: dict[str, int] = {}
    for d in devices:
        host = d.get("stowed_in_device_code") or d.get("attached_to_device_code")
        if host:
            riders[host] = riders.get(host, 0) + 1
    for m in movers:
        codes = set(m.get("codes") or [])
        used = cap = 0.0
        cargo: dict[str, float] = {}
        ride = 0
        for c in codes:
            d = by_code.get(c) or {}
            cap += float(d.get("cargo_capacity") or 0)
            used += float(d.get("cargo_used") or 0)
            for x in d.get("cargo") or []:
                if isinstance(x, dict) and x.get("resource_type"):
                    cargo[x["resource_type"]] = cargo.get(x["resource_type"], 0.0) + float(x.get("quantity") or 0)
            ride += riders.get(c, 0)
        ride -= sum(1 for c in codes if (by_code.get(c) or {}).get("stowed_in_device_code") in codes
                    or (by_code.get(c) or {}).get("attached_to_device_code") in codes)
        if cap > 0 or ride > 0:
            m["load"] = {"used": round(used), "cap": round(cap), "cargo": {k: round(v) for k, v in cargo.items()}, "riders": max(0, ride)}


def idle_carriers(devices: list[dict], logistics_fleets: set[str]) -> dict[str, dict[str, int]]:
    """{star: {device type: n}}: logistics fleet members with a hold sitting idle (not moving, not stowed or towed)."""
    out: dict[str, dict[str, int]] = {}
    for d in devices:
        if str(d.get("status") or "") != "idle" or d.get("stowed_in_device_code") or d.get("attached_to_device_code"):
            continue
        if "transport" not in (d.get("features") or []) and not float(d.get("cargo_capacity") or 0):
            continue
        if not any(t.startswith("fleet:") and t[6:] in logistics_fleets for t in d.get("tags") or []):
            continue
        s = star_of(d.get("location"))
        if s:
            t = d.get("device_type") or "device"
            out.setdefault(s, {})[t] = out.setdefault(s, {}).get(t, 0) + 1
    return out
