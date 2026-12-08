"""Logistics capacity advisor (Dashboard › Logistics capacity, owner 2026-12-08).

Is logistics short of carriers, and by how much? Read from what the last logistics pass left (logistics.KV_STATE):
each unmet request's reason says what it waits for. Those that wait for a carrier are sorted by the kind of carrier
they need (KINDS); everything else waits on something a carrier can't fix (no stockpile can spare it, outside the
relay network, a trip too long …) and is only counted.

For each kind: the logistics-fleet devices of that kind, on a job / free / neither (moving, stowed, attached, out of
comms), and the requests waiting on one. A kind is short when requests wait and none of its carriers is free. The
suggestion is sized by the kind's measured pace: logistics trips finished in the last 24 h per carrier of the kind
(a trip that fulfilled several requests counts each), so `add` more carriers would clear today's wait in about
CLEAR_HOURS while the ones you have keep up with new work. With no finished trip to measure, ROUGH_PER_CARRIER is
assumed and the card says so.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timedelta

CLEAR_HOURS = 24
ROUGH_PER_CARRIER = 4      # requests per carrier per CLEAR_HOURS when no finished trip can be measured

KINDS = {"cargo": "cargo carriers", "seat": "device carriers", "host": "carriers hosting a replicant",
         "repair": "repair devices"}
# what to add when the fleet has none of the kind to copy
DEFAULT_TYPE = {"cargo": "cargo_freighter", "seat": "surge_plate", "host": "cargo_vessel", "repair": "repair_device"}
WHY = [("cargo", re.compile(r"no logistics cargo device free|waiting for a carrier big enough")),
       ("seat", re.compile(r"no free logistics carrier with a free seat|waiting for a surge-capable carrier|^waits for a carrier$")),
       ("host", re.compile(r"hosting a replicant|needs a vessel hosting")),
       ("repair", re.compile(r"no spare logistics repair device"))]
CARGO_TYPES = ("transport_drone", "transport_hauler", "cargo_freighter", "cargo_vessel")
SEAT_TYPES = ("surge_plate", "mobile_fleet", "surge_platform", "surge_carrier")


def kind_of(why: str) -> str | None:
    for k, rx in WHY:
        if rx.search(why or ""):
            return k
    return None


def kinds_of(fd: dict, dev: dict) -> set[str]:
    """The kinds a logistics-fleet device serves (`fd`: a logistics_state fleet_devices row, `dev`: its device)."""
    t = fd.get("type") or dev.get("device_type") or ""
    out = set()
    if t in CARGO_TYPES or (dev.get("cargo_capacity") or 0) > 0:
        out.add("cargo")
    if t in SEAT_TYPES:
        out.add("seat")
    if fd.get("replicant") or dev.get("hosting_replicant"):
        out.update({"host", "seat"})
    if "repair" in (dev.get("features") or []):
        out.add("repair")
    return out


def short_reason(why: str) -> str:
    """A reason with its names and numbers taken out, so alike reasons group: 'no stockpile can spare …'."""
    s = re.sub(r"\b[0-9A-F]{8}\b", "…", why or "")   # device codes
    s = re.sub(r"\b[A-Z0-9]*[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b|\b[A-Z][A-Z0-9]{3,}\b", "…", s)
    s = re.sub(r"\d[\d,.]*", "N", s)
    s = re.split(r":|\s\(|\s—", s, maxsplit=1)[0].strip()
    return (s[:77] + "…") if len(s) > 80 else s


def advise(state: dict, devices: list[dict], busy: set[str], jobs: list[dict], now: datetime) -> dict:
    """The advisor's card. `state`: logistics_state; `busy`: devices on running jobs; `jobs`: all jobs (finished
    logistics ones give the pace)."""
    from .logistics import category
    by = {d.get("device_code"): d for d in devices}
    reqs = {r.get("id"): r for r in state.get("requests") or []}
    rows = {k: {"kind": k, "label": lbl, "total": 0, "busy": 0, "free": 0, "away": 0, "waiting": 0, "cats": Counter(),
                "types": Counter(), "done": 0} for k, lbl in KINDS.items()}
    member: dict[str, set[str]] = {}
    for fd in state.get("fleet_devices") or []:
        code = fd.get("code")
        ks = kinds_of(fd, by.get(code) or {})
        member[code] = ks
        for k in ks:
            r = rows[k]
            r["total"] += 1
            r["types"][fd.get("type") or "?"] += 1
            if code in busy:
                r["busy"] += 1
            elif fd.get("free"):
                r["free"] += 1
            else:
                r["away"] += 1
    other: Counter = Counter()
    seen: set = set()
    for u in state.get("unmet") or []:
        rid = u.get("req")
        if rid is not None:
            if rid in seen:
                continue
            seen.add(rid)
        k = kind_of(u.get("why") or "")
        if k is None:
            other[short_reason(u.get("why") or "")] += 1
            continue
        req = reqs.get(rid)
        rows[k]["waiting"] += 1
        rows[k]["cats"][category(req) if req else "devices"] += 1
    cut = (now - timedelta(hours=CLEAR_HOURS)).isoformat(timespec="seconds")
    for j in jobs:
        if j.get("rule") != "logistics" or j.get("status") != "done" or (j.get("finished_at") or "") < cut:
            continue
        meta = j.get("meta") or {}
        n = len((meta.get("logistics") or {}).get("fulfils") or []) or 1
        ks = set().union(*[member.get(c, set()) for c in [j.get("device"), *(meta.get("devices") or [])]])
        for k in ks:
            rows[k]["done"] += n
    out = []
    for k, r in rows.items():
        if not r["total"] and not r["waiting"]:
            continue
        r["pace"] = round(r["done"] / r["total"], 1) if r["total"] and r["done"] else None
        r["short"] = r["waiting"] > 0 and r["free"] == 0
        r["type"] = (r["types"].most_common(1)[0][0] if r["types"] else DEFAULT_TYPE[k]).replace("_", " ")
        r["add"] = math.ceil(r["waiting"] / (r["pace"] or ROUGH_PER_CARRIER)) if r["short"] else 0
        r["rough"] = r["short"] and not r["pace"]
        r["cats"] = [(c, n) for c, n in r["cats"].most_common()]
        del r["types"]
        out.append(r)
    waiting = sum(r["waiting"] for r in out)
    return {"at": state.get("at"), "kinds": out, "waiting": waiting, "short": [r for r in out if r["short"]],
            "other": sum(other.values()), "other_top": other.most_common(4),
            "unmet": len({u.get("req") for u in state.get("unmet") or [] if u.get("req") is not None})}
