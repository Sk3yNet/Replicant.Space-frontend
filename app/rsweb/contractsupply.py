"""Devices a contract asks for, delivered to its location.

Contracts (Contracts page) can ask for devices at the event's location as well as resources. A trade run carries
resources only, so the devices are supplied here, per contract (kv "contract_supply", {designation: entry}):

    active     delivering — set by "Deliver devices" on the Contracts page, or by a trade fleet's run on the contract
    assigned   {code: {type, at}}  spare / idle fleetless devices sent to it (tagged to:<star> at:<location> contract:<des>)
    printed    [codes]  devices that came out of its prints (tagged contract:<des> by the print)
    print_ok   {type: n}  prints you authorized (cumulative) — nothing is printed without it
    orders     [{type, factory, n, at}]  prints ordered

Each pass (engine stage contract_supply_pass, every few minutes) per active contract: what's at the location, on its way
(tagged contract:<des>) and printing counts as covered; the rest is short. Short → fleetless spare or idle devices
nearest first (within the loadouts supply range) are tagged for it, and the loadouts pass flies or carries them there
and to the exact location (the at: pin). Still short → only as many prints as you authorized, on the nearest autofactory
in range, tagged the same way. When the contract closes, leftover devices lose those tags and become spare.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone

from . import loadouts as lo
from .shapes import as_amounts

KV = "contract_supply"
ORDER_DAYS = 3           # a print not seen after this long no longer counts as on its way (unless still queued)
LOST_MINUTES = 30        # an order this old whose prints show in no queue and no printer is lost: it stops counting
ASSIGN_MINUTES = 30      # a device tagged for it whose tag hasn't shown in the device list after this long is retried


def contract_tag(des: str) -> str:
    return "contract:" + re.sub(r"[^a-z0-9\-_:.]", "", str(des).lower())[:23]


def _ts(s: str | None) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def need_of(prog: dict) -> dict[str, int]:
    return {x["device_type"]: int(x["need"]) for x in (prog.get("best") or {}).get("devices") or [] if x.get("need")}


def free_for(d: dict, t: str, hosts: set[str], busy: set[str], protect: set[str], ignore: set[str],
             stationed: set[str]) -> bool:
    """A device that may be sent to a contract: of the type, fleetless, not on its way anywhere, not run by a
    controller, not hosting a replicant, idle; at a stationed fleet's home only when it is spare there."""
    tags = set(d.get("tags") or [])
    code = d.get("device_code")
    if (d.get("device_type") or "") != t or code in hosts or code in busy or code in protect or ignore & tags:
        return False
    if any(x.startswith(("fleet:", "contract:", "to:")) for x in tags) or lo.GATHER in tags:
        return False
    if lo.FERRY_TAG in tags or "taxi" in tags or d.get("taxi_mode") == "taxi" or d.get("controller_device_code"):
        return False
    if d.get("hosting_replicant") or d.get("location_stale") or not d.get("location") or d.get("in_control_range") is False:
        return False
    if not str(d.get("status") or "").startswith(("idle", "inactive", "stowed", "deployed", "monitoring", "stationary")):
        return False
    return lo.SPARE in tags or lo.star_of(d.get("location")) not in stationed


def plan(e: dict, prog: dict, entry: dict, devices: list[dict], *, hosts: set[str], busy: set[str],
         protect: set[str] = frozenset(), ignore: set[str] = frozenset(), stationed: set[str] = frozenset(),
         blueprints: list[dict] | None = None, inventory: dict[str, dict] | None = None,
         pos: dict[str, dict] | None = None, reach: float = 0.0, now: float | None = None,
         active: bool = False, listed: float | None = None) -> dict:
    """Per device type: need, here, coming, printing, short — and (when active) devices to send and prints to order.
    Pure: the caller tags / prints and records it in the entry."""
    now = now or datetime.now(timezone.utc).timestamp()
    loc, star = e.get("location"), e.get("star") or lo.star_of(e.get("location"))
    tag = contract_tag(e["designation"])
    pos, inventory = pos or {}, inventory or {}
    bps = {b["device_type"]: b for b in blueprints or []}
    by = {d.get("device_code"): d for d in devices}
    need = need_of(prog)
    # a trade post (tradepost.py): only its own stock counts, and not what is already in a listing's escrow
    skip, tagged_only = set(e.get("_skip") or []), bool(e.get("_tagged_only"))
    assigned = {c: a for c, a in (entry.get("assigned") or {}).items()
                if c in by and (tag in (by[c].get("tags") or []) or (_ts(a.get("at")) or 0) > now - ASSIGN_MINUTES * 60)}
    # a component (pinned to a factory for a print) only inherited the tag from the item it goes into: not stock
    parts = {d["device_code"] for d in devices if lo.is_component(d)}
    notes: list[str] = []
    printed = (set(entry.get("printed") or []) - parts) | {d["device_code"] for d in devices if tag in (d.get("tags") or [])
                                                           and d["device_code"] not in assigned and d["device_code"] not in parts}
    # an order counts for ORDER_DAYS, and past that while its factory is listed: lost_prints below then drops what no
    # queue shows any more (2.8.0: 90 harmonic emitters for EILAIWO-OBJ-1 queued 12-25 would have dropped on 12-28 with
    # 76 still queued at NIO-3-L4, and print_ok had room to order all 76 again)
    orders = [o for o in entry.get("orders") or [] if (_ts(o.get("at")) or 0) > now - ORDER_DAYS * 86400
              or o.get("factory") in by]
    ordered = Counter()
    for o in orders:
        ordered[o["type"]] += int(o.get("n") or 1)
    # what came out of the orders still counted: a device first seen before a type's oldest order (an earlier print, sold
    # or escrowed since) doesn't answer it (SOL_Trader 2026-11-17: every escrowed device offset a new order, so each
    # type was printed twice). A device present but not yet stamped counts; one gone and never stamped doesn't.
    seen = entry.get("printed_seen") or {}
    first: dict[str, float] = {}
    for o in orders:
        a = _ts(o.get("at")) or 0
        first[o["type"]] = min(first.get(o["type"], a), a)

    def answers(c: str, t: str | None) -> bool:
        s = _ts(seen.get(c))
        return (c in by) if s is None else s >= first.get(t, 0) - 60

    came = Counter()
    for c in printed:
        t_ = (by.get(c) or {}).get("device_type") if c in by else (entry.get("printed_types") or {}).get(c)
        if answers(c, t_):
            came[t_] += 1
    done = {t for t in ordered if ordered[t] <= came[t]}   # an old order all of whose prints came out is forgotten
    if any(o["type"] in done and (_ts(o.get("at")) or 0) <= now - ORDER_DAYS * 86400 for o in orders):
        orders = [o for o in orders if o["type"] not in done or (_ts(o.get("at")) or 0) > now - ORDER_DAYS * 86400]
        ordered = Counter()
        for o in orders:
            ordered[o["type"]] += int(o.get("n") or 1)
    # on its way: sent lately, or still tagged and pinned here. A device printed for it that lost the tag since (released
    # to spare: SOL_Trader 2026-11-17, 40 types "supplying" for days on spares counted as coming) is not.
    ours = {c for c in assigned if c in by} | {c for c in printed if c in by and tag in (by[c].get("tags") or [])
                                               and lo.pinned_at(by[c]) == str(loc or "").upper()}
    # tagged but pinned nowhere near (a component released from its print keeps the tag): pinned again up to the gap
    strays = {c for c in printed if c in by and c not in ours and tag in (by[c].get("tags") or [])
              and by[c].get("location") != loc and c not in busy and c not in hosts}
    # an order counts as printing only while its prints show somewhere: in a factory's queue (the game's or the app's,
    # tagged for it) or being printed (live 2026-12-24: 50 fusion barges for EILAIWO-OBJ-1 vanished from the app's
    # print queue and counted as printing for the 3 days of ORDER_DAYS, so nothing printed them again)
    vanished = lost_prints(orders, ordered, came, tag, devices, now if listed is None else min(now, listed))
    if vanished:
        orders = trim_orders(orders, vanished)
        ordered = Counter()
        for o in orders:
            ordered[o["type"]] += int(o.get("n") or 1)
        notes += [f"{n}× {t} ordered but in no print queue: ordered again" for t, n in sorted(vanished.items())]
    rows, send, prints, cancel, release = [], [], [], [], []
    picked: set[str] = set()
    reserved: dict[str, Counter] = {}
    for t, n in sorted(need.items()):
        here = sum(1 for d in devices if d.get("device_type") == t and d.get("location") == loc
                   and d.get("device_code") not in skip and (not tagged_only or tag in (d.get("tags") or [])))
        coming = sorted(c for c in ours if by[c].get("device_type") == t and by[c].get("location") != loc)
        lost = sorted(c for c in strays if by[c].get("device_type") == t)
        if active:
            k = max(0, n - here - len(coming))
            for c in lost[:k]:
                send.append(by[c])
                coming.append(c)
            release += [by[c] for c in lost[k:]]
        printing = max(0, ordered[t] - came[t])
        gap = max(0, n - here - len(coming))   # what neither the site nor devices on their way cover
        short = max(0, gap - printing)
        row = {"type": t, "need": n, "here": here, "coming": coming, "printing": printing, "sending": [],
               "print": 0, "short": short, "authorized": int((entry.get("print_ok") or {}).get(t) or 0),
               "ordered": ordered[t], "cost": as_amounts((bps.get(t) or {}).get("resources")), "why": ""}
        if active and gap:   # free spares beat prints: they go even while prints are queued (2026-11-13)
            cands = [d for d in devices if d["device_code"] not in picked
                     and free_for(d, t, hosts, busy, protect, ignore, stationed)
                     and (not reach or lo._dist(lo.star_of(d.get("location")), star, pos) <= reach
                          or lo._dist(lo.star_of(d.get("location")), star, pos) >= 1e9)]
            cands.sort(key=lambda d: (d.get("location") != loc, lo._dist(lo.star_of(d.get("location")), star, pos),
                                      lo.SPARE not in (d.get("tags") or []), d["device_code"]))
            for d in cands[:gap]:
                picked.add(d["device_code"])
                row["sending"].append(d["device_code"])
                send.append(d)
            # queued prints beyond what is still missing come off the app's queue (spares sent, or ordered twice)
            extra = max(0, printing - (gap - len(row["sending"])))
            if extra:
                for o in sorted((o for o in orders if o["type"] == t), key=lambda o: o.get("at") or "", reverse=True):
                    k = min(extra, int(o.get("n") or 1))
                    if k:
                        cancel.append({"factory": o["factory"], "device_type": t, "n": k, "tag": tag, "at": o.get("at")})
                        extra -= k
                row["cancel"] = sum(c["n"] for c in cancel if c["device_type"] == t)
            row["short"] = short = max(0, gap - len(row["sending"]) - printing)
        if active and short:
            allowed = max(0, row["authorized"] - ordered[t])
            k = min(short, allowed)
            if k and t not in bps:
                row["why"] = f"no blueprint for {t}"
            elif k:
                f, why = factory_for(t, k, devices, star, busy, bps, inventory, pos, reach, reserved)
                if f:
                    prints.append({"factory": f["device_code"], "factory_star": lo.star_of(f.get("location")),
                                   "device_type": t, "n": k, "star": star, "location": loc,
                                   "tags": [lo.to_tag(star), lo.at_tag(loc), tag], "note": why})
                    row["print"] = k
                    row["short"] = short = short - k
                else:
                    row["why"] = why
            if short and not row["why"]:
                row["why"] = "authorize printing below" if not allowed else "waiting for an autofactory"
        rows.append(row)
    ready = bool(need) and all(r["here"] >= r["need"] for r in rows)
    return {"rows": rows, "send": send, "prints": prints, "cancel": cancel, "release": release, "assigned": assigned, "printed": sorted(printed),
            "orders": orders, "ready": ready, "tag": tag, "notes": notes, "lost": vanished,
            "unresolved": sum(r["short"] for r in rows),
            "to_authorize": {r["type"]: r["short"] for r in rows if r["short"] and r["authorized"] <= r["ordered"]}}


def lost_prints(orders: list[dict], ordered: Counter, came: Counter, tag: str, devices: list[dict],
                listed: float) -> dict[str, int]:
    """{type: n} of the orders' prints that show nowhere: not waiting in any print queue tagged `tag` (the device list
    lists the app's kept prints too, marked virtual), not being printed. Only orders placed LOST_MINUTES before the device list was read
    (`listed`) count, and only while their factory is in the device list (one missing shows nothing).
    A printer busy with a print of the type whose tags the device list doesn't show is counted as printing it."""
    from . import printqueue as pq
    by = {d.get("device_code") for d in devices}
    old = Counter()
    for o in orders:
        if (_ts(o.get("at")) or listed) <= listed - LOST_MINUTES * 60 and o.get("factory") in by:
            old[o["type"]] += int(o.get("n") or 1)
    if not old:
        return {}
    shown = Counter()
    for d in devices:
        for it in pq.items(d):
            if tag in it["tags"]:
                shown[it["device_type"]] += max(1, int(it.get("quantity") or 1))
        pr = d.get("printing")
        status = str(d.get("status") or "")
        if isinstance(pr, dict) and pr.get("device_type"):
            if not pr.get("tags") or tag in pr["tags"]:
                shown[pr["device_type"]] += 1
        elif status.startswith("printing") and "(" in status:
            shown[status[status.find("(") + 1:status.rfind(")")]] += 1
    out = {}
    for t, n in old.items():
        k = min(n, max(0, ordered[t] - came[t]) - shown[t])
        if k > 0:
            out[t] = k
    return out


def trim_orders(orders: list[dict], lost: dict[str, int]) -> list[dict]:
    """The orders less `lost` prints of each type, the oldest first."""
    left, out = dict(lost), []
    for o in sorted(orders, key=lambda o: o.get("at") or ""):
        n = int(o.get("n") or 1)
        k = min(n, left.get(o["type"], 0))
        left[o["type"]] = left.get(o["type"], 0) - k
        if n - k > 0:
            out.append({**o, "n": n - k})
    return out


def recent_orders(entry: dict, now: float | None = None) -> Counter:
    """{type: n} printed for it within ORDER_DAYS (what plan() counts as ordered)."""
    now = now or datetime.now(timezone.utc).timestamp()
    out: Counter = Counter()
    for o in entry.get("orders") or []:
        if (_ts(o.get("at")) or 0) > now - ORDER_DAYS * 86400:
            out[o["type"]] += int(o.get("n") or 1)
    return out


def factory_for(t: str, n: int, devices: list[dict], star: str, busy: set[str], bps: dict, inventory: dict,
                pos: dict, reach: float, reserved: dict[str, Counter]) -> tuple[dict | None, str]:
    """The nearest autofactory in range with queue room (one whose stockpile covers the cost first)."""
    from . import printqueue as pq
    cost = as_amounts((bps.get(t) or {}).get("resources"))
    cands = []
    for f in devices:
        if not lo.is_factory(f) or not lo.in_service(f) or "vessel" in (f.get("device_type") or "") or f.get("device_code") in busy or f.get("location_stale") or not f.get("location") \
                or f.get("in_control_range") is False:
            continue
        cap = int((bps.get(f.get("device_type")) or {}).get("queue_size") or f.get("queue_capacity") or 10)
        used = pq.slots_used(f) + (1 if f.get("printing") or str(f.get("status") or "").startswith("printing") else 0)
        if cap - used < 1:
            continue
        dist = lo._dist(lo.star_of(f.get("location")), star, pos)
        if reach and reach < dist < 1e9:
            continue
        stock = as_amounts(inventory.get(f.get("location")) or {})
        held = reserved.setdefault(f["location"], Counter())
        stocked = all(stock.get(r, 0.0) - held[r] >= v * n for r, v in cost.items())
        cands.append((not stocked, dist, f["device_code"], f))
    if not cands:
        return None, (f"no autofactory with queue room within {reach:g} ly of {star}" if reach
                      else "no autofactory with queue room")
    stocked_not, _, _, f = min(cands, key=lambda c: c[:3])
    for r, v in cost.items():
        reserved[f["location"]][r] += v * n
    return f, ("queued without enough stock there (it waits for materials)" if stocked_not else "")


def send_steps(d: dict, e: dict) -> list[dict]:
    """Tag a device for the contract: the loadouts pass then delivers it to the system and the exact location."""
    rem = [x for x in d.get("tags") or [] if x in (lo.SPARE, lo.STOCK) or x.startswith(("home:", "at:"))]
    return [lo.tag_step(d["device_code"], [lo.to_tag(e["star"]), lo.at_tag(e["location"]), contract_tag(e["designation"])], rem)]


def status_note(entry: dict | None) -> str:
    """One line on the device supply's last check, for the Logistics page: what is there, coming, printing, short."""
    parts = []
    for r in (entry or {}).get("rows") or []:
        name = str(r.get("type") or "").replace("_", " ")
        bits = [f"{r.get('here', 0)}/{r.get('need', 0)} {name} there"]
        if r.get("coming") or r.get("sending"):
            bits.append(f"{len(r.get('coming') or []) + len(r.get('sending') or [])} tagged for it elsewhere (Loadouts carries them)")
        if r.get("printing") or r.get("print"):
            bits.append(f"{int(r.get('printing') or 0) + int(r.get('print') or 0)} printing")
        if r.get("short"):
            bits.append(f"{r['short']} short" + (f" ({r['why']})" if r.get("why") else ""))
        parts.append(", ".join(bits))
    return "; ".join(parts)


def release_steps(d: dict, des: str) -> list[dict]:
    """The contract is over (or delivery stopped): its leftover device loses the contract's tags and becomes spare."""
    rem = [x for x in d.get("tags") or [] if x == contract_tag(des) or x.startswith(("to:", "at:"))]
    return [lo.tag_step(d["device_code"], [lo.SPARE] if lo.SPARE not in (d.get("tags") or []) else None, rem)]
